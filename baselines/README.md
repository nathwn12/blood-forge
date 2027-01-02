# baselines/ — benchmark baselines, not the product

`blood-forge` is the Blood product in `../blood/`. The Rust (`../rust/`), Go (`../go/`) and Python (`../python/`) trees in this repo are **benchmark baselines**: they implement the same frozen `SPEC.md` contract so timings and behaviour have something honest to compare against.

- Rust: `editrs-{read,write,regex,glob}.exe` (`cargo build --release --manifest-path rust/Cargo.toml`)
- Go: `edit-{read,write,regex,glob}.exe` (stdlib only, `go build` per `cmd/`)
- Python: `edit-{read,write,regex,glob}.py` over `forgers_pkg/` (stdlib only; also backs `../adapters/`)

They stay in their historical directories (see `../docs/BLOOD-FORGE-DESIGN.md` for why they were not moved). Do not add features to a baseline to make a comparison look better or worse; fixes that restore SPEC parity are welcome and must land with an eval run.

Benchmarks: `python evals/bench/run_honest_bench.py --reps 15` from the repo root; results in `../docs/reports/BENCHMARKS.md` and `../docs/BLOOD-BENCH.md`.
