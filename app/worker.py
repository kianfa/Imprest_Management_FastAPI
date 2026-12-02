from arq.connections import RedisSettings
from arq.cron import cron

from app.core.config import settings
from app.tasks.export_tasks import cleanup_old_exports, generate_export_job


class WorkerSettings:
    functions = [generate_export_job]
    cron_jobs = [cron(cleanup_old_exports, minute={0, 15, 30, 45})]
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    max_jobs = 2
    job_timeout = 300