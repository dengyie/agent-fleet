"""Default-off Task cancellation recovery composition and explicit lifecycle."""


def wire_task_recovery(app, config):
    if type(config.task_cancel_recovery_enabled) is not bool:
        raise ValueError('invalid task cancel recovery gate')
    if not config.task_cancel_recovery_enabled:
        return None
    from hub.application.task_cancel_recovery_worker import TaskCancelRecoveryWorker

    if not config.tasks_enabled:
        raise ValueError('cancel recovery requires original Task store')
    services = app.extensions['fleet']['services']
    if services.get('task_cancel_recovery') is not None:
        return services['task_cancel_recovery']
    tasks = services['tasks']
    worker = TaskCancelRecoveryWorker(tasks.task_repo, publisher=tasks.publisher,
        cancel_router=getattr(tasks, 'cancel_router', None),
        batch_size=config.task_cancel_recovery_batch_size)
    services['task_cancel_recovery'] = worker
    return worker


def start_task_recovery(app, config):
    """Called only by the process entrypoint's explicit background lifecycle."""
    if type(config.task_cancel_recovery_enabled) is not bool:
        raise ValueError('invalid task cancel recovery gate')
    if not config.task_cancel_recovery_enabled:
        return None
    from hub.application.task_cancel_recovery_worker import (
        start_task_cancel_recovery_worker,
    )

    services = app.extensions['fleet']['services']
    if services.get('task_cancel_recovery_stop') is not None:
        return services['task_cancel_recovery_stop']
    worker = services.get('task_cancel_recovery')
    if worker is None:
        return None
    stop = start_task_cancel_recovery_worker(worker,
        interval_s=config.task_cancel_recovery_interval_s)
    services['task_cancel_recovery_stop'] = stop
    return stop
