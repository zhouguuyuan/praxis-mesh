"""从 lockfile 对应的已安装生产依赖收集许可，不执行依赖代码。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / 'frontend'
lock = json.loads((FRONTEND / 'package-lock.json').read_text())
sections = ['Frontend production dependency licenses\nGenerated from frontend/package-lock.json and installed packages.\n']
for relative, record in sorted(lock['packages'].items()):
    if not relative or record.get('dev'):
        continue
    directory = (FRONTEND / relative).resolve()
    if not directory.is_relative_to((FRONTEND / 'node_modules').resolve()):
        raise ValueError('依赖目录越界：' + relative)
    metadata = json.loads((directory / 'package.json').read_text())
    name, version = metadata['name'], metadata['version']
    assert version == record['version'], (name, version, record['version'])
    assert metadata.get('license') in {'MIT', 'Apache-2.0', 'ISC', '0BSD'}, name
    sources = sorted(p for p in directory.iterdir() if p.is_file() and p.name.lower().startswith(('license', 'licence', 'copying')))
    sections.append('\n' + '=' * 72 + '\n' + name + ' ' + version + '\n')
    if sources:
        for source in sources:
            if not source.resolve().is_relative_to(directory):
                raise ValueError('许可文件链接越界：' + name)
            sections.append(source.name + '\n\n' + source.read_text() + '\n')
    elif (name, version) == ('react-remove-scroll-bar', '2.3.8'):
        # 此已发布版本没有 LICENSE 文件，上游固定提交也不可访问；不伪称取到了原文。
        assert metadata['license'] == 'MIT'
        author = metadata['author']
        sections.append('License: MIT (declared in the published package.json and README).\n'
                        'Upstream author declaration: ' + author + '\n'
                        'The published package has no LICENSE file; no copyright year is stated.\n'
                        'The following is the standard MIT permission and disclaimer text,\n'
                        'not a recovered upstream license file.\n\n'
                        + 'Permission is hereby' + (ROOT / 'LICENSE').read_text().split('Permission is hereby', 1)[1])
    else:
        raise ValueError('缺少许可全文，需要人工核对：' + name)
output = ROOT / 'licenses/frontend-dependencies.txt'
output.write_text(''.join(sections))
print(str(output.relative_to(ROOT)))
