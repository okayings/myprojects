"""Redis-backed trust scores and Bayesian updates."""
import math
import time

from .infrastructure import redis_client

def apply_time_decay(user_id):
    last_active = redis_client.get(f"last_active_{user_id}")
    current_score = float(redis_client.get(f"s_behavior_{user_id}") or 70)

    if not last_active:
        redis_client.set(f"last_active_{user_id}", time.time())
        return int(current_score)

    elapsed_seconds = time.time() - float(last_active)
    decay_rate = 0.001
    decayed_score = current_score * math.exp(-decay_rate * elapsed_seconds)
    if current_score >= 60.0:
        decayed_score = max(60.0, decayed_score)
    else:
        decayed_score = max(20.0, decayed_score)
    if int(decayed_score) < int(current_score):
        redis_client.set(f"s_behavior_{user_id}", decayed_score)
        redis_client.set(f"last_active_{user_id}", time.time())

    return int(decayed_score)

def bayesian_update(user_id, event_type):
    events = {
        'mfa_success': {'p_e_t': 0.99, 'p_e_not_t': 0.01},
        'mfa_fail': {'p_e_t': 0.10, 'p_e_not_t': 0.90},
        'ip_drift': {'p_e_t': 0.20, 'p_e_not_t': 0.80},
        'violation': {'p_e_t': 0.05, 'p_e_not_t': 0.95}
    }
    if event_type not in events: return

    prior_score = float(redis_client.get(f"s_behavior_{user_id}") or 70)
    prior_prob = max(0.01, min(0.99, prior_score / 100.0))

    p_e_t = events[event_type]['p_e_t']
    p_e_not_t = events[event_type]['p_e_not_t']

    marginal_likelihood = (p_e_t * prior_prob) + (p_e_not_t * (1 - prior_prob))
    posterior_prob = (p_e_t * prior_prob) / marginal_likelihood

    new_score = int(posterior_prob * 100)
    redis_client.set(f"s_behavior_{user_id}", new_score)
    redis_client.set(f"last_active_{user_id}", time.time())
    return new_score

def get_trust_score(user_id):
    """权重矩阵实时计算主体的综合信任评分"""
    s_b = apply_time_decay(user_id)
    s_n = int(redis_client.get(f"s_network_{user_id}") or 0)

    # 设备失联熔断机制
    last_beat = redis_client.get(f"last_device_beat_{user_id}")

    if not last_beat or (time.time() - float(last_beat) > 15):
        s_d = 0
    else:
        s_d = int(redis_client.get(f"s_device_{user_id}") or 0)

    ts = (0.4 * s_b) + (0.3 * s_n) + (0.3 * s_d)
    return int(ts), s_b, s_n, s_d
