---
name: darja-proposal-clusterer
description: Semantic deduplication and normalization of Tunisian Darja, Arabizi, and French municipal infrastructure proposals.
---

# DarjaProposalClustererSkill

- **Implementation**: `backend/tunisovereign_core/proposal_clusterer_skill.py`
- **Unit Tests**: `backend/tunisovereign_core/test_proposal_clusterer.py`

## When to Use
Use when a citizen submits a new municipal proposal in Tunisian Darja, Arabizi (`dhaw`, `tri9`, `houma`, `nzidou`), Arabic (`ضو`, `طريق`, `حومة`), or French (`éclairage`, `route`, `quartier`) and you need to detect duplicate municipal needs within the same municipality.

## Contract
- `execute(source, candidates, threshold=0.60) -> dict`
- Enforces `0 < threshold <= 1` and same-municipality filtering (`municipality_id`).
- Returns `requires_human_review: True` and ranked `matches` with `similarity_score`.
