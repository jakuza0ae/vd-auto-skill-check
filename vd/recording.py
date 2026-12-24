"""Compact video + exact decision timestamps. Writing never blocks the decision loop.

New recordings store one H.264/MP4 stream instead of thousands of PNG files.
The JSONL sidecar remains authoritative for capture/decision timing, so replay
uses video only as the image transport. Legacy vd-roi-v1 recordings remain
readable.
"""
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time

import cv2

from .image_io import read_image


FORMAT='vd-video-v2'
LEGACY_FORMAT='vd-roi-v1'
VIDEO_NAME='frames.mp4'
ENCODER_PIPE_TIMEOUT=.5


def source_digest():
    root=Path(__file__).resolve().parents[1]
    digest=hashlib.sha256()
    for path in sorted([root/'run.py',*root.glob('vd/*.py'),*root.glob('native/*.py'),
                        *root.glob('native/*.cpp'),root/'run-vulkan.py',
                        *root.glob('native/vulkan_layer/*.cpp'),
                        *root.glob('native/vulkan_layer/*.h')]):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _ffmpeg_encoder():
    ffmpeg=shutil.which('ffmpeg')
    if ffmpeg is None:
        raise RuntimeError('ffmpeg is required for compact recording')
    try:
        probe=subprocess.run([ffmpeg,'-hide_banner','-encoders'],capture_output=True,
                             text=True,timeout=10,check=False)
        if 'libx264' in probe.stdout:
            return ffmpeg,'libx264'
    except (OSError,subprocess.TimeoutExpired):
        pass
    return ffmpeg,'mpeg4'


class _EncoderWatchdog:
    """Unblock the writer by ending its own encoder if a pipe call stalls."""

    def __init__(self, proc):
        self.proc=proc
        self.cv=threading.Condition()
        self.deadline=None
        self.expired=False
        self.closed=False
        self.thread=threading.Thread(target=self._watch,name='VD-encoder-watchdog',daemon=True)
        self.thread.start()

    def _watch(self):
        with self.cv:
            while not self.closed:
                if self.deadline is None:
                    self.cv.wait()
                    continue
                remaining=self.deadline-time.monotonic()
                if remaining>0:
                    self.cv.wait(remaining)
                    continue
                self.expired=True
                try:
                    self.proc.kill()
                except OSError:
                    pass
                return

    def call(self, operation, *args):
        with self.cv:
            self.deadline=time.monotonic()+ENCODER_PIPE_TIMEOUT
            self.cv.notify()
        try:
            return operation(*args)
        finally:
            with self.cv:
                self.deadline=None
                self.cv.notify()
                if self.expired:
                    raise TimeoutError(f'Video encoder pipe stalled for {ENCODER_PIPE_TIMEOUT:g} s')

    def close(self):
        with self.cv:
            self.closed=True
            self.cv.notify()
        self.thread.join()


class Recorder:
    def __init__(self, directory, *, metadata, capacity=120, record_video=True):
        self.directory=Path(directory)
        self.directory.mkdir(parents=True,exist_ok=False)
        self.record_video=bool(record_video)
        self.ffmpeg,self.video_codec=(_ffmpeg_encoder() if self.record_video else (None,None))
        self.metadata=dict(format=FORMAT,source_sha256=source_digest(),
                           video=VIDEO_NAME if self.record_video else None,
                           video_codec=self.video_codec,
                           video_lossless=False,video_recorded=self.record_video,**metadata)
        self.queue=queue.Queue(maxsize=capacity)
        self.dropped=0
        self.written=0
        self.events_dropped=0
        self.events_written=0
        self.error=None
        self.video_error=None
        self.closed=False
        self.interrupted=False
        self.writer_proc=None
        self.writer_finished=False
        self._write_manifest(dict(self.metadata,complete=False,writer_complete=False,
                                  recording_state='started'))
        self.thread=threading.Thread(target=self._write,name='VD-recording',daemon=True)
        self.thread.start()

    def _write_manifest(self, metadata):
        temporary=self.directory/'manifest.json.tmp'
        temporary.write_text(json.dumps(metadata,indent=2)+'\n')
        temporary.replace(self.directory/'manifest.json')

    def submit(self, frame, *, decision_time, held, state, events):
        if self.closed:
            raise RuntimeError('Recorder closed')
        if self.error:
            raise RuntimeError('Recorder failed: '+self.error)
        row=dict(sequence=frame.sequence,media_time=frame.media_time,
                 received_time=frame.received_time,consumed_time=frame.consumed_time,
                 timestamp_kind=frame.timestamp_kind,pts_ns=frame.pts_ns,
                 negotiated_caps=frame.negotiated_caps,synthetic=frame.synthetic,
                 decision_time=decision_time,held=held,state=state,events=events,
                 source_present_id=getattr(frame,'source_present_id',None),
                 source_generation=getattr(frame,'source_generation',None),
                 source_epoch=getattr(frame,'source_epoch',None),
                 source_acquired_time=getattr(frame,'source_acquired_time',None),
                 source_accumulated_frames=getattr(frame,'source_accumulated_frames',None),
                 copy_completed_time=getattr(frame,'copy_completed_time',None),
                 published_time=getattr(frame,'published_time',None))
        try:
            self.queue.put_nowait((frame.image.copy() if self.record_video else False,row))
        except queue.Full:
            self.dropped+=1
            return False
        return True

    def event(self, event):
        if self.closed:
            raise RuntimeError('Recorder closed')
        if self.error:
            raise RuntimeError('Recorder failed: '+self.error)
        item=(None,dict(event))
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            with self.queue.mutex:
                if len(self.queue.queue)>=self.queue.maxsize:
                    frame_index=next((i for i,queued in enumerate(self.queue.queue)
                                     if queued is not None and queued[0] is not None),None)
                    if frame_index is None:
                        self.events_dropped+=1
                        return
                    del self.queue.queue[frame_index]
                    self.queue.unfinished_tasks-=1
                    self.dropped+=1
                self.queue.queue.append(item)
                self.queue.unfinished_tasks+=1
                self.queue.not_empty.notify()

    def _start_encoder(self,image, *, stderr=subprocess.PIPE):
        if image.ndim!=3 or image.shape[2]!=3:
            raise ValueError('Recorder expects BGR images')
        height,width=image.shape[:2]
        fps=float(self.metadata.get('requested_fps') or 60)
        if not 1<=fps<=240:
            fps=60.0
        command=[self.ffmpeg,'-hide_banner','-loglevel','error','-y',
                 '-filter_threads','1',
                 '-f','rawvideo','-pix_fmt','bgr24','-s:v',f'{width}x{height}',
                 '-r',f'{fps:g}','-i','pipe:0','-an']
        if self.video_codec=='libx264':
            command += ['-c:v','libx264','-threads:v','1','-preset','veryfast','-crf','18',
                        '-pix_fmt','yuv420p','-movflags','+faststart']
        else:
            command += ['-c:v','mpeg4','-threads:v','1','-q:v','3','-pix_fmt','yuv420p']
        command += [str(self.directory/VIDEO_NAME)]
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                              stderr=stderr)
        if hasattr(os,'setpriority'):
            try:
                os.setpriority(os.PRIO_PROCESS,proc.pid,
                               max(os.getpriority(os.PRIO_PROCESS,proc.pid),10))
            except OSError:
                pass
        self.metadata['video_width']=width
        self.metadata['video_height']=height
        self.metadata['video_nominal_fps']=fps
        return proc,(height,width)

    @staticmethod
    def _discard_encoder(proc):
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=.5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.stdin.close()
        except OSError:
            pass

    def _disable_video(self, error, proc, diagnostics):
        self._discard_encoder(proc)
        detail=''
        if diagnostics is not None:
            try:
                end=diagnostics.seek(0, os.SEEK_END)
                diagnostics.seek(max(0,end-4096))
                detail=diagnostics.read().decode(errors='replace').strip()
            except OSError:
                pass
        self.video_error=str(error)+(': '+detail if detail else '')
        self.record_video=False
        self.metadata.update(video=None,video_recorded=False)

    def _write(self):
        proc=None
        watchdog=None
        diagnostics=None
        shape=None
        try:
            with (self.directory/'frames.jsonl').open('x') as log, \
                    (self.directory/'events.jsonl').open('x') as events:
                while True:
                    item=self.queue.get()
                    if item is None:
                        break
                    image,row=item
                    if image is None:
                        events.write(json.dumps(row,allow_nan=False,separators=(',',':'))+'\n')
                        events.flush()
                        self.events_written+=1
                        continue
                    if image is not False and self.record_video:
                        try:
                            if proc is None:
                                diagnostics=tempfile.TemporaryFile()
                                proc,shape=self._start_encoder(image,stderr=diagnostics)
                                self.writer_proc=proc
                                watchdog=_EncoderWatchdog(proc)
                            if image.shape[:2]!=shape:
                                raise ValueError(f'Frame size changed from {shape[::-1]} to {image.shape[1::-1]}')
                            watchdog.call(proc.stdin.write,image.tobytes(order='C'))
                            row['video_frame']=self.written
                        except (OSError,ValueError) as exc:
                            self._disable_video(exc,proc,diagnostics)
                            proc=None
                            if watchdog is not None:
                                watchdog.close()
                                watchdog=None
                            if diagnostics is not None:
                                diagnostics.close()
                                diagnostics=None
                    log.write(json.dumps(row,allow_nan=False,separators=(',',':'))+'\n')
                    if not self.record_video:
                        log.flush()
                    self.written+=1
                if proc is not None:
                    try:
                        watchdog.call(proc.stdin.close)
                        code=proc.wait(timeout=.25 if self.interrupted else 30)
                        if code:
                            raise OSError(f'Video encoder exited {code}')
                    except (OSError,subprocess.TimeoutExpired) as exc:
                        if self.interrupted:
                            self._discard_encoder(proc)
                            return
                        self._disable_video(exc,proc,diagnostics)
            self.writer_finished=True
        except Exception as exc:
            if not self.interrupted:
                self.error=str(exc)
            self._discard_encoder(proc)
        finally:
            if watchdog is not None:
                watchdog.close()
            if diagnostics is not None:
                diagnostics.close()

    def close(self, *, interrupted=False):
        if self.closed:
            return
        self.closed=True
        self.interrupted=interrupted
        if interrupted:
            self.metadata['interrupted']=True
            self.metadata['runtime_error']='KeyboardInterrupt'
            with self.queue.mutex:
                pending=list(self.queue.queue)
                if self.record_video:
                    frame_indexes=[i for i,item in enumerate(pending) if item[0] is not None]
                    keep_frames=set(frame_indexes[-8:])
                    pending=[item for i,item in enumerate(pending)
                             if item[0] is None or i in keep_frames]
                    self.dropped+=len(frame_indexes)-len(keep_frames)
                self.queue.queue.clear()
                self.queue.queue.extend(pending)
                self.queue.queue.append(None)
                self.queue.not_empty.notify()
            self.thread.join(timeout=.7)
            if self.thread.is_alive() and self.writer_proc is not None and self.writer_proc.poll() is None:
                self.writer_proc.kill()
                self.thread.join(timeout=.2)
        else:
            while self.thread.is_alive():
                try:
                    self.queue.put(None,timeout=.1)
                    break
                except queue.Full:
                    continue
            self.thread.join()
        writer_complete=(self.writer_finished and self.error is None
                         and self.dropped==0 and self.events_dropped==0)
        video_path=self.directory/VIDEO_NAME
        result=dict(self.metadata,frames_written=self.written,frames_dropped=self.dropped,
                    events_written=self.events_written,events_dropped=self.events_dropped,
                    video_bytes=video_path.stat().st_size if video_path.exists() else 0,
                    video_error=self.video_error,
                    writer_error=self.error,
                    writer_complete=writer_complete,
                    complete=(writer_complete and self.video_error is None
                              and not self.metadata.get('runtime_error')
                              and self.metadata.get('capture_sequences_skipped',0)==0))
        result['recording_state']='closed'
        self._write_manifest(result)
        if self.error:
            raise RuntimeError('Recorder failed: '+self.error)

    def __enter__(self):
        return self

    def __exit__(self,exc_type,*exc):
        self.close(interrupted=exc_type is not None and issubclass(exc_type,KeyboardInterrupt))


class ConsoleEvents:
    """Best-effort live output, independent of capture and the recording writer."""

    def __init__(self, stream, capacity=64):
        self.queue=queue.Queue(maxsize=capacity)
        self.closed=threading.Event()
        self.enqueued=0
        self.written=0
        self.dropped=0
        self.error=None
        self.thread=None
        try:
            fd=os.dup(stream.fileno())
        except (AttributeError, OSError, ValueError) as exc:
            self.error=str(exc)
            return
        # Write through an owned descriptor so a stuck write never locks the
        # Python stdout buffer during interpreter shutdown.
        self.thread=threading.Thread(target=self._write,args=(fd,),
                                     name='VD-console',daemon=True)
        try:
            self.thread.start()
        except BaseException:
            os.close(fd)
            raise

    def submit(self, event):
        if self.error is not None:
            self.dropped+=1
            return
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            self.dropped+=1
        else:
            self.enqueued+=1

    def _write(self, fd):
        try:
            while not (self.closed.is_set() and self.queue.empty()):
                event=self.queue.get()
                if event is None:
                    return
                remaining=memoryview((json.dumps(event)+'\n').encode('ascii'))
                while remaining:
                    count=os.write(fd,remaining)
                    if count==0:
                        raise OSError('Console write made no progress')
                    remaining=remaining[count:]
                self.written+=1
        except (OSError, TypeError, ValueError) as exc:
            self.error=str(exc)
        finally:
            os.close(fd)

    def close(self):
        self.closed.set()
        if self.thread is not None:
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass
            self.thread.join(timeout=.1)
        written=self.written
        return dict(written=written,dropped=self.dropped,pending=self.enqueued-written,
                    stalled=self.thread is not None and self.thread.is_alive(),
                    error=self.error)


def _read_legacy(directory):
    with (directory/'frames.jsonl').open() as stream:
        for line in stream:
            row=json.loads(line)
            path=(directory/row['image']).resolve()
            if not path.is_relative_to(directory/'frames'):
                raise ValueError('Image outside recording directory')
            image=read_image(path,cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError('Missing or invalid recording image: '+str(path))
            yield row,image


def _read_video(directory,manifest):
    video=(directory/manifest.get('video',VIDEO_NAME)).resolve()
    if not video.is_relative_to(directory):
        raise ValueError('Video outside recording directory')
    capture=cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise ValueError('Missing or invalid recording video: '+str(video))
    try:
        with (directory/'frames.jsonl').open() as stream:
            expected=0
            for line in stream:
                row=json.loads(line)
                if row.get('video_frame')!=expected:
                    raise ValueError('Non-sequential video frame index')
                ok,image=capture.read()
                if not ok or image is None:
                    raise ValueError(f'Video ended before frame {expected}')
                yield row,image
                expected+=1
            ok,_=capture.read()
            if ok:
                raise ValueError('Video contains more frames than frames.jsonl')
    finally:
        capture.release()


def read_recording(directory):
    directory=Path(directory).resolve()
    manifest=json.loads((directory/'manifest.json').read_text())
    fmt=manifest.get('format')
    if fmt==LEGACY_FORMAT:
        yield from _read_legacy(directory)
        return
    if fmt==FORMAT:
        if manifest.get('video_error'):
            raise ValueError('Recording video unavailable: '+manifest['video_error'])
        if not manifest.get('video_recorded',True):
            raise ValueError('This events-only recording has no video frames to replay')
        yield from _read_video(directory,manifest)
        return
    raise ValueError('Unsupported recording format')


def summarize_recording(directory):
    """Return compact diagnostics without decoding images/video."""
    directory=Path(directory).resolve()
    manifest=json.loads((directory/'manifest.json').read_text())
    reasons=Counter()
    motion_reasons=Counter()
    plan_grades=Counter()
    frames=0
    first=None
    last=None
    with (directory/'frames.jsonl').open() as stream:
        for line in stream:
            row=json.loads(line)
            frames+=1
            at=row.get('decision_time')
            if isinstance(at,(int,float)):
                first=at if first is None else first
                last=at
            state=row.get('state') or {}
            reasons[state.get('reason') or 'UNKNOWN']+=1
            motion_reasons[state.get('motion_reason') or 'UNKNOWN']+=1
            plan=state.get('plan')
            if plan:
                plan_grades[plan.get('target_grade') or 'UNKNOWN']+=1
    event_kinds=Counter()
    end_reasons=Counter()
    events_path=directory/'events.jsonl'
    if events_path.exists():
        with events_path.open() as stream:
            for line in stream:
                event=json.loads(line)
                event_kinds[event.get('kind') or 'UNKNOWN']+=1
                if event.get('kind')=='END':
                    end_reasons[event.get('reason') or 'UNKNOWN']+=1
    total_bytes=sum(p.stat().st_size for p in directory.rglob('*') if p.is_file())
    return dict(format=manifest.get('format'),frames=frames,
                duration_seconds=(last-first if first is not None and last is not None else None),
                size_bytes=total_bytes,reasons=dict(reasons),
                motion_reasons=dict(motion_reasons),plan_grades=dict(plan_grades),
                event_kinds=dict(event_kinds),end_reasons=dict(end_reasons),
                frames_dropped=manifest.get('frames_dropped'),
                capture_sequences_skipped=manifest.get('capture_sequences_skipped'),
                complete=manifest.get('complete'))
