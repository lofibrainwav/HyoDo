# HyoDo repository guidance

> **형 시스템의 기준:** HyoDo·HYOJA는 형의 시스템이고 Claude와 Codex는 그 시스템을 따르는 LLM입니다. 규칙의 기준은 `~/gyeoljaedae-receipts/state/GOAL.md`와 `hyodori-protocol`(`~/.hermes/skills/hyodori-protocol/SKILL.md`)입니다. 이 파일이 그 둘과 어긋나면 그 둘이 우선합니다.

Instructions for coding agents working in this repository.

## Agent constitution (SSOT)

HyoDo agents must observe before changing. Evidence is not authority; a score
or receipt is not approval; source is not package; package is not served
runtime; merged is not served; and `UNOBSERVED` is not `GREEN`.

The six virtues are independent lenses, not one canonical aggregate:

- Truth / 眞
- Goodness / 善
- Beauty / 美
- Benevolence / 仁
- Hyo / 孝
- Eternity / 永

HyoDo carries its share of verification burden without creating avoidable human
burden. Inspect, change minimally, verify, and report only what was actually
observed. If a repository document contradicts this constitution, report the
drift first; edit it only when the current task grants scope to do so.

## Product boundary

HyoDo is a public, host-neutral, model-agnostic trust, evidence, policy, and
attestation layer. The integrating host or harness owns orchestration, memory,
retrieval, runtime, execution, and final authority. The host also owns and
configures any virtue-weighted lens or profile built on HyoDo's six virtues and
decides action authorization separately from any lens result. HyoDo is not
KINGDOM. Canonical boundary: `docs/PRODUCT_BOUNDARY.md`.

The canonical virtue set is exactly six: Truth / 眞, Goodness / 善, Beauty / 美,
Benevolence / 仁, Hyo / 孝, and Eternity / 永. A virtue is not evidence;
evidence is not a decision; a score or receipt is not authority. Merged is not
served, and UNOBSERVED is not GREEN. KINGDOM-specific behavior is upstreamed
only when it generalizes into a reusable public primitive.

- `hyodo/` is the public Python package and primary release surface.
- `tests/` contains the public package tests.

Do not describe HyoDo as a universal project scanner. The public `hyodo check`
path supports BYOG project checks, while HyoDo's own full verification requires
a checkout containing `pyproject.toml` and `hyodo/`; these are separate scopes.

## Working rules

- Inspect the current implementation and tests before editing.
- Keep changes focused; preserve unrelated user work.
- Never commit credentials or populated `.env` files.
- Keep public documentation in English.
- Treat scores as review signals, never as merge or deployment authority.
- Do not report a skipped or zero-gate run as success.

## Verification

Use Python 3.10 or newer. The preferred full check is:

```bash
bash scripts/verify-public.sh
```

For focused work, run the relevant subset:

```bash
python -m ruff check hyodo tests
python -m ruff format --check hyodo tests
python -m pyright hyodo
python -m pytest tests -q --tb=short
```

Before finishing, inspect `git diff`, verify local documentation links, and
report tests that were actually run.

## Documentation

- [README.md](./README.md): public product overview
- [QUICK_START.md](./QUICK_START.md): first-run instructions
- [CONTRIBUTING.md](./CONTRIBUTING.md): contribution workflow
- [SECURITY.md](./SECURITY.md): security policy
- [docs/README.md](./docs/README.md): documentation index
- [docs/PRODUCT_BOUNDARY.md](./docs/PRODUCT_BOUNDARY.md): HyoDo/host
  product boundary contract
