import fcntl
import hashlib
import os
from pathlib import Path
import stat
from uuid import UUID


FILES = frozenset({'source.docx', 'artifact.part', 'artifact.pptx', 'source.pdf', 'presentation.pdf',
                   'source.pdf.part', 'presentation.pdf.part'})


class StorageError(ValueError):
    pass


def storage_id(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise StorageError('storage_unavailable') from None
    return value


class PrivateFiles:
    def __init__(self, root, names=FILES):
        self.names = names
        path = Path(root)
        if not path.is_absolute() or '..' in path.parts:
            raise StorageError('unsafe_storage_root')
        descriptor = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        try:
            for index, part in enumerate(path.parts[1:]):
                if index == len(path.parts[1:]) - 1:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = following
            info = os.fstat(descriptor)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise StorageError('unsafe_storage_root')
            self.fd = descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def close(self):
        os.close(self.fd)

    def create(self, identifier):
        os.mkdir(storage_id(identifier), mode=0o700, dir_fd=self.fd)
        os.fsync(self.fd)

    def lock(self, identifier, shared=False):
        directory = os.open(storage_id(identifier), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        lock_fd = None
        try:
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise StorageError('unsafe_storage_path')
            lock_fd = os.open('.lease.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            info = os.fstat(lock_fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
                raise StorageError('unsafe_storage_path')
            fcntl.flock(lock_fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return FileLease(self, identifier, directory, lock_fd)
        except BaseException:
            os.close(directory)
            if lock_fd is not None:
                os.close(lock_fd)
            raise

    def usage(self):
        total = 0
        for name in os.listdir(self.fd):
            storage_id(name)
            directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
            try:
                for filename in os.listdir(directory):
                    if filename not in self.names | {'.lease.lock'}:
                        raise StorageError('unsafe_storage_path')
                    info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise StorageError('unsafe_storage_path')
                    total += info.st_size
            finally:
                os.close(directory)
        return total


class FileLease:
    def __init__(self, store, identifier, directory, lock_fd):
        self.store = store
        self.identifier = identifier
        self.directory = directory
        self.lock_fd = lock_fd

    def close(self):
        if self.directory is not None:
            os.close(self.directory)
            os.close(self.lock_fd)
            self.directory = None

    def require_open(self):
        if self.directory is None:
            raise StorageError('storage_lease_closed')

    def open(self, name):
        self.require_open()
        if name not in self.store.names:
            raise StorageError('unsafe_storage_path')
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
            os.close(descriptor)
            raise StorageError('unsafe_storage_path')
        return os.fdopen(descriptor, 'rb')

    def write(self, name, content):
        self.require_open()
        if name not in self.store.names:
            raise StorageError('unsafe_storage_path')
        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.directory)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(self.directory)

    def publish(self, source='artifact.part', target='artifact.pptx'):
        self.require_open()
        if source not in self.store.names or target not in self.store.names:
            raise StorageError('unsafe_storage_path')
        os.rename(source, target, src_dir_fd=self.directory, dst_dir_fd=self.directory)
        os.fsync(self.directory)

    def unlink(self, name):
        self.require_open()
        if name not in self.store.names:
            raise StorageError('unsafe_storage_path')
        try:
            info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StorageError('unsafe_storage_path')
            os.unlink(name, dir_fd=self.directory)
            os.fsync(self.directory)
        except FileNotFoundError:
            pass

    def digest(self, name):
        digest = hashlib.sha256()
        size = 0
        with self.open(name) as stream:
            for chunk in iter(lambda: stream.read(65536), b''):
                digest.update(chunk)
                size += len(chunk)
        return size, digest.hexdigest()

    def remove(self):
        self.require_open()
        if set(os.listdir(self.directory)) - (self.store.names | {'.lease.lock'}):
            raise StorageError('unsafe_storage_path')
        for name in self.store.names:
            self.unlink(name)
        os.unlink('.lease.lock', dir_fd=self.directory)
        os.rmdir(self.identifier, dir_fd=self.store.fd)
        os.fsync(self.store.fd)