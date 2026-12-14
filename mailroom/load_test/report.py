from collections import Counter, defaultdict

from mailroom.load_test.client import Sample


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def summarize(samples: list[Sample]) -> dict:
    """Count, statuses and latency (ms) of the samples, overall and per method."""

    by_method = defaultdict(list)
    for sample in samples:
        by_method[sample.name].append(sample)
    summary = {"all": summarize_group(samples)}
    for name, group in sorted(by_method.items()):
        summary[name] = summarize_group(group)
    return summary


def summarize_group(samples: list[Sample]) -> dict:
    seconds = [s.seconds for s in samples]
    span = (max(s.started + s.seconds for s in samples) - min(s.started for s in samples)) if samples else 0
    errors = Counter(s.error for s in samples if s.error and s.status != 429)
    return {
        "requests": len(samples),
        "per_second": round(len(samples) / span, 1) if span else 0,
        "statuses": dict(sorted(Counter(s.status for s in samples).items())),
        "p50_ms": round(percentile(seconds, 0.5) * 1000),
        "p95_ms": round(percentile(seconds, 0.95) * 1000),
        "p99_ms": round(percentile(seconds, 0.99) * 1000),
        "max_ms": round(max(seconds, default=0) * 1000),
        "errors": dict(errors.most_common(5)),
    }


def summarize_windows(samples: list[Sample]) -> dict:
    """What a fixed one-minute limit let through: accepted per clock minute, and the most accepted
    in any 60 seconds, which a fixed window allows to reach twice the limit across a boundary."""

    accepted = sorted(s.started for s in samples if s.status == 200)
    per_minute = Counter(int(t) // 60 for t in accepted)
    most, left = 0, 0
    for right, moment in enumerate(accepted):
        while moment - accepted[left] >= 60:
            left += 1
        most = max(most, right - left + 1)
    first_refusal = next(
        (s.started for s in sorted(samples, key=lambda s: s.started) if s.status == 429), None
    )
    start = min((s.started for s in samples), default=0)
    return {
        "accepted_per_clock_minute": [per_minute[minute] for minute in sorted(per_minute)],
        "most_accepted_in_any_60s": most,
        "first_429_after_s": round(first_refusal - start, 1) if first_refusal else None,
        "statuses": dict(sorted(Counter(s.status for s in samples).items())),
    }
