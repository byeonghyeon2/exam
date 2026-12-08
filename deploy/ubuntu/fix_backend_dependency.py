"""Remove only the MySQL hard dependency from the existing backend unit."""
from pathlib import Path
import re
import shutil
import tempfile


def corrected_unit(text: str) -> str:
    section = ''
    result = []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith('['):
            section = stripped
        match = re.fullmatch(r'\s*Requires\s*=([^\r\n]*)(\r?\n)?', line)
        if section == '[Unit]' and match:
            value = match.group(1)
            if value.rstrip().endswith('\\'):
                raise ValueError('Continued Requires directive needs manual review; no changes made.')
            dependencies = value.split()
            if 'mysql.service' in dependencies:
                remaining = [item for item in dependencies if item != 'mysql.service']
                if remaining:
                    result.append('Requires=' + ' '.join(remaining) + (match.group(2) or ''))
                continue
        result.append(line)
    return ''.join(result)


def main() -> None:
    target = Path('/etc/systemd/system/exam-backend.service')
    if target.is_symlink() or not target.is_file():
        raise RuntimeError('Expected a regular backend unit; no changes made.')
    original = target.read_bytes()
    updated = corrected_unit(original.decode('utf-8')).encode('utf-8')
    if updated == original:
        print('UNCHANGED: backend unit has no direct MySQL hard dependency')
        return
    backup = Path(tempfile.mkdtemp(prefix='dependency-fix.', dir='/var/lib/exam-deploy'))
    shutil.copy2(target, backup / target.name)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        staged.write(updated)
        staged_path = Path(staged.name)
    try:
        shutil.copystat(target, staged_path)
        staged_path.replace(target)
    finally:
        staged_path.unlink(missing_ok=True)
    print(f'UPDATED: backend unit; backup: {backup}')


if __name__ == '__main__':
    main()
