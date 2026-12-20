"""会话按整组时间排序，但只为可能删除的组留存逐文件身份。"""
import os
import sys
import weakref
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean/src'))
from tc import config, engine  # noqa: E402  # pyright: ignore[reportMissingImports]


def test_kept_sessions_release_records_but_still_count_for_min_keep(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'HOME', tmp_path)
    project = tmp_path / '.claude/projects/-fixture'
    project.mkdir(parents=True)
    ids = [f'00000000-0000-0000-0000-{i:012d}' for i in range(8)]
    # 截止时间为 100。最近三组包含恰好到期边界的组和两个仍较新的组。
    for sid, newest in zip(ids, [1, 2, 3, 4, 5, 100, 101, 102]):
        transcript = project / (sid + '.jsonl')
        transcript.touch()
        folder = project / sid
        folder.mkdir()
        child = folder / 'part'
        child.touch()
        os.utime(child, (newest, newest))
        os.utime(folder, (1, 1))
        os.utime(transcript, (1, 1))

    policy = dict(id='fixture', name='fixture', enabled=True, kind='claude_sessions', root=str(project.parent),
                  min_keep=3, retention_days=14, pinned_sessions=[ids[0]])
    context = {'sessions': {ids[1]}, 'refs': {str(project / ids[2] / 'part')}}
    original = engine.tree
    kept = []

    def observe(paths, **kwargs):
        assert all(ref() is None for ref in kept)
        group = original(paths, **kwargs)
        if paths[0].stem in {*ids[:2], *ids[5:]}:
            kept.append(weakref.ref(group))
        return group

    monkeypatch.setattr(engine, 'tree', observe)
    candidates, skipped = engine.collect(policy, context=context, now=14 * 86400 + 100)
    assert len(kept) == 5 and all(ref() is None for ref in kept)
    assert [c.roots[0].stem for c in candidates] == [ids[4], ids[3]]
    assert len(skipped) == 6
    assert any(ids[2] in reason and '活动引用' in reason for reason in skipped)
    for group in candidates:
        assert len(group.records) == 3
        assert all(engine.stamp(path.lstat()) == expected for path, expected in group.records)
