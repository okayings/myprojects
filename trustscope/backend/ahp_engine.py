"""AHP baseline calculation with the original consistency fallback and history stub."""
import logging
from contextlib import closing

import numpy as np

from .db import get_db_connection
from .infrastructure import get_redis

logger = logging.getLogger(__name__)
FACTORS = {"role": 0, "dept": 1, "history": 2}
DEFAULT_MATRIX = np.array([[1, 3, 5], [1 / 3, 1, 2], [1 / 5, 1 / 2, 1]], dtype=float)
FALLBACK_WEIGHTS = np.array([0.5, 0.3, 0.2])


def get_dynamic_ahp_matrix(conn):
    matrix = DEFAULT_MATRIX.copy()
    for row, col, value in conn.execute(
        "SELECT factor_row, factor_col, weight_value FROM ahp_matrix_config"
    ):
        if row in FACTORS and col in FACTORS and row != col:
            if not np.isfinite(value) or value <= 0:
                logger.warning("Invalid persisted AHP weight; using default matrix")
                return DEFAULT_MATRIX.copy()
            matrix[FACTORS[row], FACTORS[col]] = value
            matrix[FACTORS[col], FACTORS[row]] = 1 / value
    return matrix


def calculate_ahp_weights(matrix):
    """Normalize the principal eigenvector and retain the original CR threshold."""
    eig_val, eig_vec = np.linalg.eig(matrix)
    principal = np.argmax(np.real(eig_val))
    max_eig_val = np.real(eig_val[principal])
    vector = np.real(eig_vec[:, principal])
    weights = vector / vector.sum()
    cr = ((max_eig_val - matrix.shape[0]) / (matrix.shape[0] - 1)) / 0.52
    logger.info("AHP lambda_max=%.4f, CR=%.4f", max_eig_val, cr)
    if cr >= 0.1 or not np.all(np.isfinite(weights)) or np.any(weights <= 0):
        logger.warning("AHP consistency check failed; applying original baseline weights")
        return FALLBACK_WEIGHTS.copy()
    return weights


def fetch_external_history_score(user_id):
    """The original project uses a local IAM/HR history fixture."""
    history = {"liu_taihong": 100, "wang_wu": 70, "sun_ba": 70}
    return history.get(user_id, 85)


def recompute_base_scores(conn):
    """Update SQLite in the caller's transaction and return values for Redis."""
    weights = calculate_ahp_weights(get_dynamic_ahp_matrix(conn))
    attributes = {
        (row["attribute_type"], row["attribute_value"]): row["score"]
        for row in conn.execute("SELECT attribute_type, attribute_value, score FROM attribute_scores_config")
    }
    scores = {}
    for user in conn.execute("SELECT id, role, department FROM users"):
        uid = user["id"]
        factors = [
            attributes.get(("role", user["role"]), 60),
            attributes.get(("dept", user["department"]), attributes.get(("department", user["department"]), 60)),
            fetch_external_history_score(uid),
        ]
        score = int(np.round(np.dot(weights, factors)))
        conn.execute("UPDATE users SET base_score = ? WHERE id = ?", (score, uid))
        scores[uid] = score
    return scores


def sync_scores(scores, cache=None):
    """Publish recalculated scores and revoke sessions below the original 60 cutoff."""
    import time
    cache = cache if cache is not None else get_redis()
    with cache.pipeline() as pipe:
        for uid, score in scores.items():
            pipe.set(f"s_behavior_{uid}", score)
            if score < 60:
                pipe.set(f"jwt_revoke_{uid}", time.time())
        pipe.execute()


def run_ahp_scoring():
    with closing(get_db_connection()) as conn, conn:
        scores = recompute_base_scores(conn)
    sync_scores(scores)
    logger.info("Updated %s baseline scores", len(scores))
    return scores


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_ahp_scoring()
