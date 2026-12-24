"""受控声明文件写回：不覆盖并行出现的新文件，原对象保留为可核对备份。"""
import os
from pathlib import Path
import stat
import tempfile

from machinepilot.config import ConfigError
from machinepilot.plugins.clean import directory, identity, _rename_no_replace, _fsync
from machinepilot.plugins.smart_organizer.engine import _mkdir


def replace_checked(root, name, text, expected, *, run_id):
    root=Path(root)
    if Path(name).name!=name or name in {'','.', '..'}:
        raise ConfigError('写回仅允许资源根内的明确文件名')
    backup_dir=Path('.machinepilot-updates')/run_id
    _mkdir(root,backup_dir)
    fd,temporary=tempfile.mkstemp(dir=root,prefix='.machinepilot-candidate-')
    temporary=Path(temporary)
    try:
        with os.fdopen(fd,'w') as stream:
            stream.write(text);stream.flush();os.fsync(stream.fileno())
        with directory(root) as root_fd,directory(root/backup_dir) as backup_fd:
            if expected is not None:
                info=os.stat(name,dir_fd=root_fd,follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or identity(info)!=expected['identity']:
                    raise ConfigError('写回前源文件已变化')
                _rename_no_replace(name,name,root_fd,backup_fd)
                moved=os.stat(name,dir_fd=backup_fd,follow_symlinks=False)
                if identity(moved)!=expected['identity']:
                    try:_rename_no_replace(name,name,backup_fd,root_fd)
                    except OSError:pass
                    raise ConfigError('移动期间源文件变化；原对象保留在恢复目录，不覆盖并行工作')
                os.chmod(temporary,stat.S_IMODE(info.st_mode))
            try:
                _rename_no_replace(temporary.name,name,root_fd,root_fd)
            except OSError:
                if expected is not None:
                    try:_rename_no_replace(name,name,backup_fd,root_fd)
                    except OSError:pass
                raise
            _fsync(root_fd,backup_fd)
        return str(root/backup_dir/name) if expected is not None else None
    finally:
        temporary.unlink(missing_ok=True)
