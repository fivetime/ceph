#!/usr/bin/python3
"""CEPH_RECLAIM_LOCKS against the MDS of this container, through libcephfs.

A client takes two file locks and dies. Its successor reclaims the session
with CEPH_RECLAIM_LOCKS and sets one of the locks again. No other client may
get either lock before the successor says that it has finished, and only the
one that was not set again after it.
"""
import ctypes
import errno
import fcntl
import os
import sys
import time

CEPH_RECLAIM_RESET = 1
CEPH_RECLAIM_LOCKS = 2
LOCK_A = (0, 10)
LOCK_B = (100, 10)

lib = ctypes.CDLL('libcephfs.so.2')
P = ctypes.c_void_p
lib.ceph_mount_perms.restype = P
lib.ceph_finish_reclaim.restype = None
lib.ceph_set_uuid.restype = None
lib.ceph_set_session_timeout.restype = None


class Flock(ctypes.Structure):
    _fields_ = [('l_type', ctypes.c_short), ('l_whence', ctypes.c_short),
                ('l_start', ctypes.c_longlong), ('l_len', ctypes.c_longlong),
                ('l_pid', ctypes.c_int)]


def check(what, got, want):
    print('  %-58s %s' % (what, 'ok' if got == want else
                           'FAILED: %r, expected %r' % (got, want)))
    if got != want:
        sys.exit(1)


class Client:
    def __init__(self):
        self.cm = P()
        assert lib.ceph_create(ctypes.byref(self.cm), None) == 0
        assert lib.ceph_conf_read_file(self.cm, None) == 0
        assert lib.ceph_init(self.cm) == 0
        lib.ceph_set_session_timeout(self.cm, 60)

    def reclaim(self, uuid, flags):
        r = lib.ceph_start_reclaim(self.cm, uuid.encode(), flags)
        if flags == CEPH_RECLAIM_RESET:
            lib.ceph_finish_reclaim(self.cm)
        lib.ceph_set_uuid(self.cm, uuid.encode())
        return r

    def finish(self):
        lib.ceph_finish_reclaim(self.cm)

    def mount(self, name):
        assert lib.ceph_mount(self.cm, b'/') == 0
        root, inode, self.fh = P(), P(), P()
        stx = ctypes.create_string_buffer(1024)
        assert lib.ceph_ll_lookup_root(self.cm, ctypes.byref(root)) == 0
        r = lib.ceph_ll_create(
            self.cm, root, name.encode(), 0o666, os.O_RDWR | os.O_CREAT,
            ctypes.byref(inode), ctypes.byref(self.fh), stx, 0, 0,
            P(lib.ceph_mount_perms(self.cm)))
        assert r == 0, r

    def lock(self, span, owner):
        fl = Flock(fcntl.F_WRLCK, os.SEEK_SET, span[0], span[1], 0)
        return lib.ceph_ll_setlk(self.cm, self.fh, ctypes.byref(fl),
                                 ctypes.c_uint64(owner), 0)

    def close(self):
        lib.ceph_unmount(self.cm)
        lib.ceph_release(self.cm)


def dying_client(uuid):
    c = Client()
    if c.reclaim(uuid, CEPH_RECLAIM_RESET) != -errno.ENOENT:
        os._exit(2)
    c.mount(uuid)
    if c.lock(LOCK_A, 1) or c.lock(LOCK_B, 1):
        os._exit(3)
    os._exit(0)     # no unmount: the session and its locks stay behind


def main():
    uuid = 'smoke-%d' % os.getpid()
    pid = os.fork()
    if pid == 0:
        dying_client(uuid)
    check('a client takes two locks and dies',
          os.WEXITSTATUS(os.waitpid(pid, 0)[1]), 0)

    new = Client()
    check('its successor reclaims with CEPH_RECLAIM_LOCKS',
          new.reclaim(uuid, CEPH_RECLAIM_LOCKS), 0)
    new.mount(uuid)
    other = Client()
    other.mount(uuid)
    check('another client, first lock', other.lock(LOCK_A, 2), -errno.EAGAIN)
    check('another client, second lock', other.lock(LOCK_B, 2), -errno.EAGAIN)
    check('the successor sets the first lock again', new.lock(LOCK_A, 1), 0)
    check('another client, second lock', other.lock(LOCK_B, 2), -errno.EAGAIN)
    new.finish()
    check('after the end: another client, first lock',
          other.lock(LOCK_A, 2), -errno.EAGAIN)
    r = -errno.EAGAIN
    for _ in range(50):
        r = other.lock(LOCK_B, 2)
        if r != -errno.EAGAIN:
            break
        time.sleep(0.1)
    check('after the end: another client, second lock', r, 0)
    other.close()
    new.close()

    none = Client()
    check('CEPH_RECLAIM_LOCKS with no session to reclaim',
          none.reclaim('nobody-%d' % os.getpid(), CEPH_RECLAIM_LOCKS),
          -errno.ENOENT)
    none.mount('nobody')
    none.close()
    print('smoke test passed')


main()
