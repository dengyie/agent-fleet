"""Assemble source-owned GET receipts only with the existing Workbench gate."""


def wire_workbench_receipts(app, config):
    if not config.workbench_enabled:
        return
    from hub.application.workbench_receipt_service import WorkbenchReceiptService

    fleet = app.extensions['fleet']
    services = fleet['services']
    workbench = services['workbench']

    def active(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active(actor) if accounts is not None else True

    def native_authorized(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active_admin(actor) if accounts is not None else True

    sessions = services.get('sessions')
    if sessions is not None:
        # This read admission is independent of the optional W3 migration.
        # It neither installs inbox evidence nor opens source stores here.
        sessions.inbox_authorize = native_authorized
    services['workbench_receipts'] = WorkbenchReceiptService(codec=workbench.codec,
        platform=fleet.get('platform_repository'), sessions=sessions,
        queue=services.get('prompt_queue'), actor_authorized=active,
        native_authorized=native_authorized)
