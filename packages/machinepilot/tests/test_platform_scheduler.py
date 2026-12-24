from pathlib import Path
import threading
import time

import pytest

from machinepilot.core.application import Application
from machinepilot.core.scheduler import AutomationScheduler
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.store import BusyError
from test_platform_execution import resource,wait


def until(predicate, seconds=8):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        value=predicate()
        if value:return value
        time.sleep(.04)
    raise AssertionError('未在限时内观察到预期状态')


def test_cron_timezone_external_owner_and_single_daemon(tmp_path):
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    saved=resource(layout,'smart-health',tmp_path,{}, {})
    saved.schedule.owner='daemon';saved.schedule.cron='0 3 * * *';saved.schedule.trigger='cron';saved.schedule.timezone='Asia/Shanghai'
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    scheduler=AutomationScheduler(app);app.scheduler=scheduler
    try:
        scheduler.start()
        job=scheduler.scheduler.get_job('resource:fixture')
        assert str(job.trigger.timezone)=='Asia/Shanghai' and job.max_instances==1 and job.coalesce
        assert scheduler.views()['fixture']['next_run'] is not None
        with pytest.raises(BusyError):AutomationScheduler(app).start()
        saved=app.registry.get('fixture');saved.schedule.unit='fixture.timer';saved.schedule.owner='systemd'
        app.registry.save(saved.model_dump(),expected_revision=saved.revision);scheduler.reload()
        assert scheduler.scheduler.get_job('resource:fixture') is None
        assert scheduler.views()['fixture']['state']=='external'
    finally:app.close()


def test_watchdog_debounce_real_organize_and_persistent_dedup(tmp_path):
    root=tmp_path/'files';root.mkdir();layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    saved=resource(layout,'smart-organizer',root,{'rules':[{'pattern':'*.pdf','destination':'papers'}]},{'write':True,'restore':True})
    saved.schedule.owner='daemon';saved.schedule.trigger='file';saved.schedule.debounce_seconds=.15
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    scheduler=AutomationScheduler(app);app.scheduler=scheduler
    try:
        scheduler.start()
        (root/'a.pdf').write_text('paper')
        until(lambda:(root/'papers/a.pdf').is_file())
        until(lambda:app.history() and app.history()[0]['status'] not in {'pending','running'})
        # 同一个输入版本不重复提交，跨 Scheduler 实例仍从同一游标识别。
        signature=['explicit-test',1]
        queued=scheduler.fire('fixture',signature)
        if queued:wait(layout,queued['run_id'])
        before=len(app.history())
        assert scheduler.fire('fixture',signature) is None
        assert len(app.history())==before
    finally:app.close()


def test_same_anomaly_does_not_starve_debounce_and_recovery_cancels(tmp_path):
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    saved=resource(layout,'smart-health',tmp_path,{}, {})
    saved.schedule.owner='daemon';saved.schedule.trigger='anomaly';saved.schedule.event_source='source';saved.schedule.debounce_seconds=.1
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    scheduler=AutomationScheduler(app);app.scheduler=scheduler
    fired=threading.Event();calls=[]
    scheduler.fire=lambda *args:(calls.append(args),fired.set())
    scheduler.resources={'fixture':app.registry.get('fixture')}
    try:
        scheduler.event('fixture',['anomaly','source',['memory_percent']],.1)
        timer=scheduler.timers['fixture']
        for _ in range(10):scheduler.event('fixture',['anomaly','source',['memory_percent']],.1)
        assert scheduler.timers['fixture'] is timer
        assert fired.wait(2) and len(calls)==1
        scheduler.event('fixture',['anomaly','source',['memory_percent']],30)
        scheduler.anomalies()  # 没有来源异常结果，相当于已恢复/尚未观察到异常。
        assert 'fixture' not in scheduler.timers
    finally:app.close()


def test_safe_preflight_retry_is_bounded_and_dispatch_unknown_is_not_replayed(tmp_path,monkeypatch):
    import machinepilot.core.scheduler as module
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    saved=resource(layout,'smart-health',tmp_path,{}, {})
    saved.schedule.owner='daemon';saved.schedule.trigger='interval';saved.schedule.interval_seconds=60
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    scheduler=AutomationScheduler(app);app.scheduler=scheduler;scheduler.running=True
    calls=[]
    def broken_state(*args):raise OSError('fixture temporary state read failure')
    monkeypatch.setattr(module,'State',broken_state)
    monkeypatch.setattr(app,'submit',lambda resource_id:calls.append(resource_id) or {'run_id':'fixture-only'})
    try:
        assert scheduler.fire('fixture')['status']=='retry_next_trigger'
        monkeypatch.setattr(module,'State',State)
        assert scheduler.fire('fixture')=={'run_id':'fixture-only'}
        assert calls==['fixture'] and not scheduler.errors
        monkeypatch.setattr(module,'State',broken_state)
        assert [scheduler.fire('fixture')['status'] for _ in range(3)]==['retry_next_trigger','retry_next_trigger','blocked']
        assert scheduler.fire('fixture') is None
        scheduler.errors.clear();monkeypatch.setattr(module,'State',State)
        def unknown(resource_id):calls.append(resource_id);raise OSError('fixture dispatch outcome unknown')
        monkeypatch.setattr(app,'submit',unknown)
        assert scheduler.fire('fixture')['status']=='blocked'
        assert scheduler.fire('fixture') is None
        assert calls==['fixture','fixture']
    finally:app.close()


def test_pending_recovery_and_dead_running_never_replayed(tmp_path):
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-health',tmp_path,{}, {})
    current=app.registry.get('fixture');plan=app.executor.plan('fixture')
    with State(layout.paths.state) as state:
        pending=state.queue('fixture','operate',{'resource':current.model_dump(mode='json'),'plan':plan.model_dump(mode='json'),'source_run':None,'execution_pin':app.executor._pin(current)})
        dead=state.queue('dead','operate',{})
        state.claim(dead);state.db.execute('UPDATE run_requests SET owner_pid=-1 WHERE run_id=?',(dead,));state.db.commit()
    with State(layout.paths.state) as state:assert state.recover()==[dead]
    scheduler=AutomationScheduler(app);app.scheduler=scheduler
    try:
        scheduler.start()
        assert wait(layout,pending)['status']=='success'
        assert app.run(dead)['status']=='unknown'
    finally:app.close()
