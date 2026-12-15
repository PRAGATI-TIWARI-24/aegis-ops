from dataclasses import dataclass

# Standard AWS Fargate Linux/x86 rate card (ap-south-1 / us-east-1 baseline)
VCPU_PER_HOUR_USD = 0.04048
MEM_GB_PER_HOUR_USD = 0.004445
USD_TO_INR = 84.50


@dataclass(frozen=True)
class ContainerSpec:
    vcpu: float = 1.5
    memory_gb: float = 0.75  # Matches sandbox 768 MB container cap
    cluster_scale_multiplier: int = 10  # Scales 1 sandbox service -> 10-service prod tier for monthly FinOps view


def hourly_cost_per_replica_usd(spec: ContainerSpec = ContainerSpec()) -> float:
    return (spec.vcpu * VCPU_PER_HOUR_USD) + (spec.memory_gb * MEM_GB_PER_HOUR_USD)


def step_cost_usd(
    replicas: int,
    step_seconds: float = 5.0,
    spec: ContainerSpec = ContainerSpec(),
) -> float:
    """Cost incurred by running `replicas` containers for one telemetry interval."""
    return replicas * hourly_cost_per_replica_usd(spec) * (step_seconds / 3600.0)


def summarize_finops(
    total_step_cost_usd: float,
    wasted_step_cost_usd: float,
    total_duration_sec: float,
    spec: ContainerSpec = ContainerSpec(),
) -> dict:
    """Projects short sandbox experiment cost into realistic monthly production USD & INR."""
    seconds_in_month = 30.0 * 24.0 * 3600.0
    duration = max(total_duration_sec, 1.0)
    projection_factor = (seconds_in_month / duration) * spec.cluster_scale_multiplier

    monthly_usd = total_step_cost_usd * projection_factor
    monthly_waste_usd = wasted_step_cost_usd * projection_factor

    return {
        "sandbox_cost_usd": round(total_step_cost_usd, 6),
        "sandbox_waste_usd": round(wasted_step_cost_usd, 6),
        "projected_monthly_usd": round(monthly_usd, 2),
        "projected_monthly_inr": round(monthly_usd * USD_TO_INR, 2),
        "projected_monthly_waste_usd": round(monthly_waste_usd, 2),
        "projected_monthly_waste_inr": round(monthly_waste_usd * USD_TO_INR, 2),
    }