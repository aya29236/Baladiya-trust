---
name: quadratic-funding-math
description: Exact Decimal quadratic funding matching calculation and municipal budget-envelope cap simulation.
---

# QuadraticFundingMathSkill

- **Implementation**: `backend/tunisovereign_core/funding_skill.py` (orchestrated by `backend/tunisovereign_core/funding.py`)
- **Unit Tests**: `backend/tunisovereign_core/test_funding.py`

## When to Use
Use whenever computing citizen direct contributions vs. municipal matching pool allocations under the quadratic funding formula $(\sum \sqrt{c_i})^2 - \sum c_i$ with 3-decimal (`0.001` TND) precision.

## Contract
- `execute(contributions_by_user: dict) -> dict`
- Rejects non-positive, non-finite, or >3-decimal values.
- Returns `contributors_count`, `direct_contributions`, and `theoretical_matching`.
- Preview simulations (`preview_budget`) must never mutate balances; real disbursements require `ProjectFundingPlan` and `MilestoneValidation`.
