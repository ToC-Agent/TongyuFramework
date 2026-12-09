"""Build the source-only Mac client bundle without reading runtime data."""
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]


def main():
    files = [Path(name) for name in (
        'README-MAC.md', 'install-mac.sh', 'start-mac.sh', 'desktop/requirements.txt',
    )]
    files.extend(sorted(p.relative_to(ROOT) for p in (ROOT / 'desktop/tongyu_desktop').glob('*.py')))
    for relative in files:
        source = ROOT / relative
        if not source.is_file() or source.resolve() != source.absolute():
            raise RuntimeError(f'Expected a regular source file: {relative}')

    destination = ROOT / 'artifacts'
    destination.mkdir(exist_ok=True)
    archive = destination / 'TongyuDesktop-mac.zip'
    with ZipFile(archive, 'w', ZIP_DEFLATED) as output:
        for relative in files:
            output.write(ROOT / relative, 'TongyuDesktop-mac/' + relative.as_posix())
    with ZipFile(archive) as output:
        if output.testzip() is not None:
            raise RuntimeError('Archive CRC check failed')
        for relative in files:
            if output.read('TongyuDesktop-mac/' + relative.as_posix()) != (ROOT / relative).read_bytes():
                raise RuntimeError(f'Archive content mismatch: {relative}')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n', encoding='utf-8')
    print(f'{archive}: {len(files)} source/script/document files; CRC and content checks passed')


if __name__ == '__main__':
    main()
