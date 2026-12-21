"""Platform notifications only wake the worker. Its scans own all database updates."""
import ctypes
import os
import sys
import struct
from pathlib import Path

IN_CLOSE_WRITE = 0x8
IN_MOVE = 0xc0
IN_CREATE_DELETE = 0x300
IN_SELF = 0xc00
IN_ATTRIB = 0x4
IN_INVALID = 0xe000  # unmount, queue overflow, ignored
IN_ISDIR = 0x40000000
IN_ONLYDIR = 0x01000000
IN_DONT_FOLLOW = 0x02000000
MASK = IN_CLOSE_WRITE | IN_MOVE | IN_CREATE_DELETE | IN_SELF | IN_ATTRIB | IN_ONLYDIR | IN_DONT_FOLLOW
HEADER = struct.Struct('=iIII')


def rebuild_needed(raw):
    pos = 0
    while pos < len(raw):
        _, mask, _, length = HEADER.unpack_from(raw, pos)
        if mask & (IN_SELF | IN_INVALID | IN_ISDIR):
            return True
        pos += HEADER.size + length
    return False


def linux_events(path, stop, wake, live):
    import select
    libc = ctypes.CDLL(None, use_errno=True)
    init = libc.inotify_init1
    init.argtypes = [ctypes.c_int]
    add = libc.inotify_add_watch
    add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]

    def fail(error):
        raise error

    while not stop.is_set():
        fd = init(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            raise OSError(ctypes.get_errno(), 'inotify_init1')
        try:
            count = 0
            for current, dirs, _ in os.walk(path, onerror=fail, followlinks=False):
                if stop.is_set():
                    return
                if add(fd, os.fsencode(current), MASK) < 0:
                    raise OSError(ctypes.get_errno(), 'inotify_add_watch')
                count += 1
                dirs[:] = [d for d in dirs if not d.startswith('.') and not (Path(current)/d).is_symlink()]
            if not count:
                return
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            live.set()
            wake.set()  # close the race between directory discovery and watch setup
            while not stop.is_set():
                if not poll.poll(200):
                    continue
                raw = os.read(fd, 65536)
                wake.set()
                if not raw or rebuild_needed(raw):
                    break
        finally:
            live.clear()
            os.close(fd)


def watch(path, stop, wake, live):
    try:
        if sys.platform.startswith('linux'):
            linux_events(path, stop, wake, live)
        elif os.name == 'nt':
            windows_events(path, stop, wake, live)
    except (OSError, AttributeError) as exc:
        print('Native monitoring unavailable. Periodic scan retained.', exc, flush=True)
    finally:
        live.clear()


BACKEND = 'Win32' if os.name == 'nt' else 'inotify' if sys.platform.startswith('linux') else None

def windows_events(path,stop,wake,live):
    import ctypes as c
    from ctypes import wintypes as w
    k=c.WinDLL('kernel32',use_last_error=True)
    start=k.FindFirstChangeNotificationW
    start.argtypes=[w.LPCWSTR,w.BOOL,w.DWORD]
    start.restype=w.HANDLE
    wait=k.WaitForSingleObject
    wait.argtypes=[w.HANDLE,w.DWORD]
    wait.restype=w.DWORD
    again=k.FindNextChangeNotification
    close=k.FindCloseChangeNotification
    again.argtypes=close.argtypes=[w.HANDLE]
    h=start(str(path),True,0x1|0x2|0x8|0x10)
    if h in (None,c.c_void_p(-1).value): return
    try:
        live.set()
        wake.set()
        while not stop.is_set():
            code=wait(h,500)
            if code==258: continue
            if code!=0 or not again(h): break
            wake.set()
    finally:
        live.clear()
        close(h)

