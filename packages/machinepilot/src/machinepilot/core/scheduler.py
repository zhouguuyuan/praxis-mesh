"""APScheduler 3.x + watchdog；systemd owner 不进入内部调度。"""
import json
from pathlib import Path
import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from machinepilot.config import ConfigError
from machinepilot.store import BusyError, write_lock
from .state import State


class FileEvents(FileSystemEventHandler):
    def __init__(self, owner, resource):
        self.owner, self.resource = owner, resource

    def on_any_event(self, event):
        if event.event_type not in {'created', 'modified', 'deleted', 'moved'}:
            return
        paths = [event.src_path, getattr(event, 'dest_path', '')]
        if any(any(part.startswith(('.machinepilot-', '.git')) for part in Path(value).parts) for value in paths if value):
            return
        facts = []
        for value in paths:
            if not value:
                continue
            try:
                stat = Path(value).lstat()
                facts.append([value, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size])
            except OSError:
                facts.append([value, 'missing'])
        self.owner.event(self.resource.id, ['file', event.event_type, facts], self.resource.schedule.debounce_seconds)


class AutomationScheduler:
    def __init__(self, application):
        self.app = application
        self.scheduler = BackgroundScheduler(daemon=True, job_defaults={'coalesce': True, 'max_instances': 1, 'misfire_grace_time': 60})
        self.observer = Observer()
        self.resources = {}
        self.fingerprint = None
        self.mutex = threading.RLock()
        self.timers = {}
        self.pending_inputs = {}
        self.errors = {}
        self.watches = []
        self.lock = None
        self.running = False

    def start(self):
        self.lock = write_lock(self.app.layout.paths.state / 'daemon')
        self.lock.__enter__()
        try:
            self.running = True
            self.reload()
            self.scheduler.add_job(self.reload, 'interval', seconds=10, id='configuration-reload', replace_existing=True)
            self.scheduler.add_job(self.anomalies, 'interval', seconds=3, id='health-events', replace_existing=True)
            self.scheduler.start()
            self.observer.start()
            # pending 尚未被任何执行者 claim，无副作用，可以恢复；running 仅标 unknown。
            with State(self.app.layout.paths.state) as state:
                rows = state.db.execute("SELECT r.id,q.request FROM runs r JOIN run_requests q ON q.run_id=r.id WHERE r.status='pending'").fetchall()
            for row in rows:
                request = json.loads(row['request'])
                event = threading.Event()
                with self.app.executor.mutex:
                    self.app.executor.events[row['id']] = event
                target = self.app._clean_run if request.get('legacy_clean') else self.app._legacy_run if request.get('legacy') else self.app.executor._run
                self.app.executor.pool.submit(target, row['id'], event)
        except BaseException:
            self.stop()
            raise

    def _trigger(self, resource):
        schedule = resource.schedule
        zone = None if schedule.timezone == 'local' else schedule.timezone
        if schedule.trigger == 'interval':
            return IntervalTrigger(seconds=schedule.interval_seconds, timezone=zone)
        if schedule.trigger == 'cron':
            return CronTrigger.from_crontab(schedule.cron, timezone=zone)
        return None

    def reload(self):
        with self.mutex:
            resources = self.app.registry.list()
            active = {p['id'] for p in self.app.catalog.list() if p['enabled']}
            fingerprint = json.dumps([r.model_dump(mode='json') for r in resources], sort_keys=True) + repr(sorted(active))
            if fingerprint == self.fingerprint:
                return
            self.resources = {r.id: r for r in resources}
            for job in self.scheduler.get_jobs():
                if job.id.startswith('resource:'):
                    self.scheduler.remove_job(job.id)
            for watch in self.watches:
                self.observer.unschedule(watch)
            self.watches.clear()
            for timer in self.timers.values():
                timer.cancel()
            self.timers.clear()
            self.pending_inputs.clear()
            self.errors.clear()
            for resource in resources:
                schedule = resource.schedule
                if not resource.enabled or resource.plugin not in active or schedule.owner != 'daemon':
                    continue
                try:
                    trigger = self._trigger(resource)
                    if trigger:
                        with State(self.app.layout.paths.state) as state:
                            cursor = state.db.execute('SELECT last_run FROM schedule_state WHERE resource_id=?', (resource.id,)).fetchone()
                        # 保留停机前游标，APScheduler 负责合并；不可逆运行本身不重放。
                        kwargs = {}
                        if cursor and cursor['last_run']:
                            from datetime import datetime
                            if schedule.trigger == 'interval':
                                kwargs['next_run_time'] = datetime.fromtimestamp(cursor['last_run'] + schedule.interval_seconds, trigger.timezone)
                            else:
                                kwargs['next_run_time'] = trigger.get_next_fire_time(None, datetime.fromtimestamp(cursor['last_run'] + .001, trigger.timezone))
                        self.scheduler.add_job(self.fire, trigger=trigger, args=[resource.id], id='resource:' + resource.id,
                                               coalesce=schedule.coalesce, max_instances=1, misfire_grace_time=None, **kwargs)
                    elif schedule.trigger == 'file':
                        if not resource.path or not Path(resource.path).is_dir():
                            raise ConfigError('文件触发需要存在的资源目录')
                        self.watches.append(self.observer.schedule(FileEvents(self, resource), resource.path, recursive=True))
                    elif schedule.trigger == 'anomaly' and not schedule.event_source:
                        raise ConfigError('异常触发必须声明来源资源 id')
                except (ValueError, OSError, ConfigError) as error:
                    self.errors[resource.id] = {'message':str(error),'blocked':True,'attempts':1}
            self.fingerprint = fingerprint

    def fire(self, resource_id, fingerprint=None):
        if not self.running:
            return
        previous_error = self.errors.get(resource_id,{})
        if previous_error.get('blocked'):
            return
        attempted = False
        try:
            resource = self.app.registry.get(resource_id)
            if not resource.enabled or resource.schedule.owner != 'daemon':
                return
            with State(self.app.layout.paths.state) as state:
                saved = state.db.execute('SELECT input FROM schedule_state WHERE resource_id=?', (resource_id,)).fetchone()
            encoded = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True) if fingerprint is not None else None
            if encoded and saved and saved['input'] == encoded:
                return
            attempted = True  # 进入递交后不能证明无副作用；异常时停止重放，等待显式配置变化。
            result = self.app.submit(resource_id)
            with State(self.app.layout.paths.state) as state:
                with state.db:
                    state.db.execute('INSERT INTO schedule_state(resource_id,last_run,input) VALUES(?,?,?) ON CONFLICT(resource_id) DO UPDATE SET last_run=excluded.last_run,input=excluded.input', (resource_id, time.time(), encoded))
            self.errors.pop(resource_id, None)
            return result
        except BusyError:
            return {'status': 'coalesced'}
        except (ValueError, OSError, RuntimeError) as error:
            attempts = previous_error.get('attempts',0)+1
            blocked = attempted or attempts>=3
            self.errors[resource_id] = {'message':str(error),'blocked':blocked,'attempts':attempts}
            return {'status':'blocked' if blocked else 'retry_next_trigger','error':str(error),'attempts':attempts}

    def event(self, resource_id, fingerprint, debounce):
        with self.mutex:
            if resource_id in self.timers and self.pending_inputs.get(resource_id) == fingerprint:
                return  # 持续同一异常不重置截止时间，避免采样快于去抖时永远不执行。
            old = self.timers.pop(resource_id, None)
            if old:
                old.cancel()
            def consume():
                with self.mutex:
                    if self.timers.get(resource_id) is not timer:
                        return
                    self.timers.pop(resource_id, None)
                    self.pending_inputs.pop(resource_id, None)
                self.fire(resource_id, fingerprint)
            timer = threading.Timer(debounce, consume)
            timer.daemon = True
            self.timers[resource_id] = timer
            self.pending_inputs[resource_id] = fingerprint
            timer.start()

    def anomalies(self):
        with State(self.app.layout.paths.state) as state:
            for resource in list(self.resources.values()):
                schedule = resource.schedule
                if not resource.enabled or schedule.owner != 'daemon' or schedule.trigger != 'anomaly':
                    continue
                row = state.db.execute("SELECT result FROM runs WHERE resource_id=? AND status='success' ORDER BY started DESC LIMIT 1", (schedule.event_source,)).fetchone()
                result = json.loads(row['result']) if row and row['result'] else {}
                values = result.get('data', {}).get('anomalies', [])
                # 同一持续异常不按采样抖动重复触发；恢复后清掉输入，下一次新异常才能再触发。
                if values:
                    signature = sorted(str(value.get('metric', value)) if isinstance(value, dict) else str(value) for value in values)
                    self.event(resource.id, ['anomaly', schedule.event_source, signature], schedule.debounce_seconds)
                else:
                    with self.mutex:
                        timer = self.timers.pop(resource.id, None)
                        if timer:
                            timer.cancel()
                        self.pending_inputs.pop(resource.id, None)
                    with state.db:
                        state.db.execute('UPDATE schedule_state SET input=NULL WHERE resource_id=?', (resource.id,))

    def views(self):
        jobs = {job.id.removeprefix('resource:'): job for job in self.scheduler.get_jobs() if job.id.startswith('resource:')}
        values = {}
        for resource in self.resources.values():
            job = jobs.get(resource.id)
            next_run = getattr(job, 'next_run_time', None) if job else None
            values[resource.id] = {'next_run': next_run.timestamp() if next_run else None,
                                   'state': ('blocked' if self.errors[resource.id]['blocked'] else 'retry_next_trigger') if resource.id in self.errors else 'external' if resource.schedule.owner == 'systemd' else 'running' if self.running and resource.enabled and resource.schedule.owner == 'daemon' else 'stopped',
                                   'error': self.errors.get(resource.id,{}).get('message')}
        return values

    def status(self):
        return {'running': self.running, 'owner': 'platform-daemon', 'implementation': 'APScheduler 3.x + watchdog', 'errors': dict(self.errors)}

    def stop(self):
        self.running = False
        for timer in self.timers.values():
            timer.cancel()
        self.timers.clear()
        self.pending_inputs.clear()
        if self.observer.is_alive():
            self.observer.stop()
            self.observer.join(timeout=5)
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
        if self.lock:
            self.lock.__exit__(None, None, None)
            self.lock = None
