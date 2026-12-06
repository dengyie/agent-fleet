"""Explicit queue assembly. A disabled gate constructs no queue adapters."""


def wire_prompt_queue(app, config):
    if not config.prompt_queue_enabled:
        return
    from fleet_core.session.crypto import load_encryption_key
    from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
    from hub.infrastructure.prompt_queue_observations import PromptQueueObservations
    from hub.application.prompt_queue_service import PromptQueueService
    from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher

    services=app.extensions['fleet']['services']
    sessions=services.get('sessions'); supervisor=services['supervisor']
    if (not config.supervisor_enabled or config.supervisor_command_db is None
            or sessions is None or supervisor.public_key() is None):
        raise ValueError('prompt queue requires durable supervisor, signing and session stores')
    key=load_encryption_key(config)
    if key is None:
        raise ValueError('prompt queue requires explicit encryption key')
    repository=PromptQueueRepository(config.supervisor_command_db,key=key)
    repository.init()
    observations=PromptQueueObservations(config.supervisor_command_db)
    observations.init()
    result_service=services.get('continuation_results')
    if result_service is None:
        raise ValueError('prompt queue requires continuation result store')
    service=PromptQueueService(repository,sessions,supervisor,observations,
        results=result_service.repository)
    services['prompt_queue']=service
    app.extensions['fleet']['repositories']['prompt_queue']=repository
    sessions.prompt_queue=service
    services['prompt_queue_dispatcher']=PromptQueueDispatcher(service,
        dispatch_enabled=config.prompt_queue_dispatch_enabled,batch_size=config.prompt_queue_batch_size)
    app.config['PROMPT_QUEUE_ENABLED']=True
    app.config['PROMPT_QUEUE_DISPATCH_ENABLED']=config.prompt_queue_dispatch_enabled
