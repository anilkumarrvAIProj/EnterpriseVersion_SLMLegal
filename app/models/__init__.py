# Import all models here so Alembic autogenerate finds them
from app.models.user import User, UserRole          # noqa: F401
from app.models.document import Document             # noqa: F401
from app.models.job import Job, JobStatus            # noqa: F401
from app.models.clause_result import ClauseResult   # noqa: F401
from app.models.obligation import Obligation         # noqa: F401
from app.models.anomaly_flag import AnomalyFlag      # noqa: F401
