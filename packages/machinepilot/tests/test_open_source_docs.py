"""开源交付的可运行示例、许可和本地文档链接。"""
from pathlib import Path
import re
import tomllib

import yaml

from machinepilot.core.models import Resource

ROOT = Path(__file__).resolve().parents[1]


def test_first_resource_is_disabled_manual_without_ai_or_permissions():
    resource = Resource.model_validate(yaml.safe_load((ROOT / 'examples/resources/host-health.yaml').read_text()))
    assert resource.id == 'host' and resource.plugin == 'smart-health'
    assert resource.enabled is False and resource.path is None
    assert resource.schedule.owner == resource.schedule.trigger == 'manual'
    assert resource.runtimes == {}
    assert all(value == [] if key.endswith('_paths') else value is False
               for key, value in resource.permissions.model_dump().items())


def test_distribution_retains_own_and_third_party_licenses():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
    assert project['license'] == 'MIT AND Apache-2.0 AND ISC AND 0BSD'
    for pattern in project['license-files']:
        assert list(ROOT.glob(pattern)), pattern
    assert 'MIT License' in (ROOT / 'LICENSE').read_text()
    assert 'Meta Platforms' in (ROOT / 'licenses/react.txt').read_text()
    assert 'Cole Bemis' in (ROOT / 'licenses/lucide.txt').read_text()
    assert 'Wang Yue' in (ROOT / 'src/machinepilot/plugins/smart_git/vendor/baton/NOTICE').read_text()


def test_public_document_local_links_resolve():
    files = [ROOT / name for name in ('README.md', 'README.en.md', 'CONTRIBUTING.md', 'SECURITY.md', 'THIRD_PARTY.md')]
    files += list((ROOT / 'docs').glob('*.md'))
    for document in files:
        for target in re.findall(r'\]\(([^\s)]+)\)', document.read_text()):
            if target.startswith(('http:', 'https:', '#', 'mailto:')):
                continue
            path = target.split('#', 1)[0]
            assert (document.parent / path).exists(), (document.name, target)
