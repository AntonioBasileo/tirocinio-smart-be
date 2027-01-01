"""The endpoints, one file for each role and one for the shared ones."""

from api.routes import admin, common, company, professor, student

# The order of registration: the shared endpoints first.
ROUTERS = (
    common.health,
    common.public,
    common.router,
    admin.router,
    student.router,
    professor.router,
    company.router,
)
