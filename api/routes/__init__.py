"""The endpoints, one file for each role and one for the shared ones."""

from api.routes import admin, common, host_tutor, promoter_tutor, trainee

# The order of registration: the shared endpoints first.
ROUTERS = (
    common.health,
    common.public,
    common.router,
    admin.router,
    trainee.router,
    promoter_tutor.router,
    host_tutor.router,
)
