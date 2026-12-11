"""worker / beat 启动链的依赖与入口守卫（W10 首跑故障回归）。

背景：真机首跑中 `api` / `portal` 正常，但 `worker` / `beat` 一启动就
`ModuleNotFoundError: No module named 'packaging'` 并 exit 1——根因是 kombu 的
redis transport（`kombu/transport/redis.py`）运行时 `import packaging`，而 kombu
没有把它声明成 install_requires，于是「只装 requirements.txt 的镜像」缺这个包。
api（uvicorn）不走这条导入链，所以 `/healthz` 仍是 200，问题只在容器运行态暴露。

这组用例的作用：把「celery 入口可导入 + redis transport 可导入」变成 CI 可判定的
事实——一旦 requirements.txt 漏声明运行时依赖，CI 在安装完 requirements 后跑测试
就会直接失败，而不是等到发布机上看两个容器反复退出。
"""
from __future__ import annotations


def test_packaging_available() -> None:
    """packaging 必须作为直接依赖声明（kombu redis transport 运行时需要）。"""
    import packaging  # noqa: F401

    assert packaging.__version__


def test_kombu_redis_transport_imports() -> None:
    """redis transport 是 worker/beat 的连接层，导入失败等于两个进程必然退出。"""
    import kombu.transport.redis as redis_transport

    assert redis_transport.Transport.driver_name


def test_celery_entry_point_imports() -> None:
    """compose 里 worker/beat 的 command 都用这个入口，导入失败即起不来。"""
    from app.worker.celery_app import celery_app

    assert celery_app.main == "geodata"


def test_beat_schedule_declares_three_periodic_tasks() -> None:
    """beat 的周期表必须含 W5/W6 三项：采集派发、生命周期迁移、水位巡检。"""
    from app.worker.celery_app import celery_app

    expected = {
        "harvest-dispatch-5min",
        "storage-lifecycle-daily",
        "storage-watermark-hourly",
    }
    assert expected <= set(celery_app.conf.beat_schedule)


def test_task_modules_are_importable() -> None:
    """`include=[...]` 里的任务模块要能被 worker 实际导入，否则 worker 起来也接不了任务。"""
    import app.worker.tasks.harvest  # noqa: F401
    import app.worker.tasks.storage  # noqa: F401
