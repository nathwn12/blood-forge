# Forgers benchmarks (truthful tables)

<!-- GENERATED FROM results.json by evals/bench/run_bench.py render_summary(). Regenerate: python evals/bench/run_bench.py --render-only -- Do not hand-edit numbers. -->

- Reproduce (one command, repo root): `python evals/bench_all.py`
- Host: NECESSE | OS: Windows-11-10.0.26300-SP0 | Python: 3.15.3
- Date (UTC): 2026-12-29T14:31:33+00:00 | Rounds per case: 5 | Quick: False
- errors_zero (asserted): True
- Protocol: seeded fixtures in scratch (deleted after run); fresh copy per timed run for mutating cases; every fixture warm-read immediately before timing; strictly sequential; median ms.
- Contenders: forgers-rust/go/blood/python = built per-tool dist binaries; baseline-powershell = pwsh stdlib cmdlets; baseline-python-stdlib = subprocess `python -c` stdlib snippets.

## Main table (workloads)

| workload | size | contender | median_ms | vs_best | errors |
|---|---|---|---|---|---|
| read_head_small | small 71B | forgers-rust | 9.865 | 1.00x | 0 |
| read_head_small | small 71B | forgers-go | 11.669 | 1.18x | 0 |
| read_head_small | small 71B | forgers-blood | 10.753 | 1.09x | 0 |
| read_head_small | small 71B | forgers-python | 37.628 | 3.81x | 0 |
| read_head_small | small 71B | baseline-powershell | 317.575 | 32.19x | 0 |
| read_head_small | small 71B | baseline-python-stdlib | 32.682 | 3.31x | 0 |
| read_mid_medium | medium 154991B 5000 lines | forgers-rust | 9.366 | 1.00x | 0 |
| read_mid_medium | medium 154991B 5000 lines | forgers-go | 13.243 | 1.41x | 0 |
| read_mid_medium | medium 154991B 5000 lines | forgers-blood | 12.758 | 1.36x | 0 |
| read_mid_medium | medium 154991B 5000 lines | forgers-python | 37.777 | 4.03x | 0 |
| read_mid_medium | medium 154991B 5000 lines | baseline-powershell | 323.353 | 34.52x | 0 |
| read_mid_medium | medium 154991B 5000 lines | baseline-python-stdlib | 29.745 | 3.18x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | forgers-rust | 8.497 | 1.00x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | forgers-go | 11.739 | 1.38x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | forgers-blood | 11.695 | 1.38x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | forgers-python | 32.914 | 3.87x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | baseline-powershell | 335.141 | 39.44x | 0 |
| read_tail_huge | huge 12066761B 200001 lines | baseline-python-stdlib | 53.432 | 6.29x | 0 |
| hash_10mb | 10485760B | forgers-rust | 18.855 | 1.00x | 0 |
| hash_10mb | 10485760B | forgers-go | 21.674 | 1.15x | 0 |
| hash_10mb | 10485760B | forgers-blood | 20.417 | 1.08x | 0 |
| hash_10mb | 10485760B | forgers-python | 53.41 | 2.83x | 0 |
| hash_10mb | 10485760B | baseline-powershell | 306.025 | 16.23x | 0 |
| hash_10mb | 10485760B | baseline-python-stdlib | 45.021 | 2.39x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | forgers-rust | 111.906 | 1.21x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | forgers-go | 92.746 | 1.00x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | forgers-blood | 101.502 | 1.09x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | forgers-python | 139.898 | 1.51x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | baseline-powershell | 525.457 | 5.67x | 0 |
| grep_literal_tree | corpus 650 files 15112551B | baseline-python-stdlib | 161.47 | 1.74x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | forgers-rust | 92.005 | 1.01x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | forgers-go | 91.514 | 1.00x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | forgers-blood | 118.412 | 1.29x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | forgers-python | 136.533 | 1.49x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | baseline-powershell | 520.77 | 5.69x | 0 |
| grep_regex_tree | corpus 650 files 15112551B | baseline-python-stdlib | 180.512 | 1.97x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | forgers-rust | 7.398 | 1.00x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | forgers-go | 13.013 | 1.76x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | forgers-blood | 10.017 | 1.35x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | forgers-python | 51.739 | 6.99x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | baseline-powershell | 368.678 | 49.83x | 0 |
| glob_recursive_tree | corpus 650 files 15112551B | baseline-python-stdlib | 61.368 | 8.30x | 0 |
| replace_huge | huge 12066761B 200001 lines | forgers-rust | 53.182 | 1.11x | 0 |
| replace_huge | huge 12066761B 200001 lines | forgers-go | 62.156 | 1.29x | 0 |
| replace_huge | huge 12066761B 200001 lines | forgers-blood | 48.006 | 1.00x | 0 |
| replace_huge | huge 12066761B 200001 lines | forgers-python | 89.18 | 1.86x | 0 |
| replace_huge | huge 12066761B 200001 lines | baseline-powershell | 862.688 | 17.97x | 0 |
| replace_huge | huge 12066761B 200001 lines | baseline-python-stdlib | 58.27 | 1.21x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | forgers-rust | 134.7 | 2.65x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | forgers-go | 50.902 | 1.00x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | forgers-blood | 179.662 | 3.53x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | forgers-python | 89.937 | 1.77x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | baseline-powershell | 1450.748 | 28.50x | 0 |
| regex_replace_huge | huge 12066761B 200001 lines count=1 | baseline-python-stdlib | 72.785 | 1.43x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | forgers-rust | 84.439 | 1.22x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | forgers-go | 72.646 | 1.05x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | forgers-blood | 87.475 | 1.27x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | forgers-python | 120.791 | 1.75x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | baseline-powershell | 367.971 | 5.33x | 0 |
| batch_50 | 50 files x 50 replace ops, one batch invocation | baseline-python-stdlib | 69.029 | 1.00x | 0 |

## Cold spawn (separate; not mixed into workloads)

| contender | median_ms | errors |
|---|---|---|
| forgers-rust | 6.419 | 0 |
| forgers-go | 10.211 | 0 |
| forgers-blood | 8.445 | 0 |
| forgers-python | 32.662 | 0 |
| baseline-powershell | 222.578 | 0 |
| baseline-python-stdlib | 28.93 | 0 |

## Honest losses (every forgers tie/loss vs best, generated from JSON)

Rule: sole best = win (not listed). Within 5% of best = tie. Slower than 1.05x best = loss to best.

| workload | forgers engine | median_ms | best | best_ms | verdict |
|---|---|---|---|---|---|
| read_head_small | forgers-go | 11.669 | forgers-rust | 9.865 | loses 1.18x |
| read_head_small | forgers-blood | 10.753 | forgers-rust | 9.865 | loses 1.09x |
| read_head_small | forgers-python | 37.628 | forgers-rust | 9.865 | loses 3.81x |
| read_mid_medium | forgers-go | 13.243 | forgers-rust | 9.366 | loses 1.41x |
| read_mid_medium | forgers-blood | 12.758 | forgers-rust | 9.366 | loses 1.36x |
| read_mid_medium | forgers-python | 37.777 | forgers-rust | 9.366 | loses 4.03x |
| read_tail_huge | forgers-go | 11.739 | forgers-rust | 8.497 | loses 1.38x |
| read_tail_huge | forgers-blood | 11.695 | forgers-rust | 8.497 | loses 1.38x |
| read_tail_huge | forgers-python | 32.914 | forgers-rust | 8.497 | loses 3.87x |
| hash_10mb | forgers-go | 21.674 | forgers-rust | 18.855 | loses 1.15x |
| hash_10mb | forgers-blood | 20.417 | forgers-rust | 18.855 | loses 1.08x |
| hash_10mb | forgers-python | 53.41 | forgers-rust | 18.855 | loses 2.83x |
| grep_literal_tree | forgers-rust | 111.906 | forgers-go | 92.746 | loses 1.21x |
| grep_literal_tree | forgers-blood | 101.502 | forgers-go | 92.746 | loses 1.09x |
| grep_literal_tree | forgers-python | 139.898 | forgers-go | 92.746 | loses 1.51x |
| grep_regex_tree | forgers-rust | 92.005 | forgers-go | 91.514 | tie (within 5%) |
| grep_regex_tree | forgers-blood | 118.412 | forgers-go | 91.514 | loses 1.29x |
| grep_regex_tree | forgers-python | 136.533 | forgers-go | 91.514 | loses 1.49x |
| glob_recursive_tree | forgers-go | 13.013 | forgers-rust | 7.398 | loses 1.76x |
| glob_recursive_tree | forgers-blood | 10.017 | forgers-rust | 7.398 | loses 1.35x |
| glob_recursive_tree | forgers-python | 51.739 | forgers-rust | 7.398 | loses 6.99x |
| replace_huge | forgers-rust | 53.182 | forgers-blood | 48.006 | loses 1.11x |
| replace_huge | forgers-go | 62.156 | forgers-blood | 48.006 | loses 1.29x |
| replace_huge | forgers-python | 89.18 | forgers-blood | 48.006 | loses 1.86x |
| regex_replace_huge | forgers-rust | 134.7 | forgers-go | 50.902 | loses 2.65x |
| regex_replace_huge | forgers-blood | 179.662 | forgers-go | 50.902 | loses 3.53x |
| regex_replace_huge | forgers-python | 89.937 | forgers-go | 50.902 | loses 1.77x |
| batch_50 | forgers-rust | 84.439 | baseline-python-stdlib | 69.029 | loses 1.22x |
| batch_50 | forgers-go | 72.646 | baseline-python-stdlib | 69.029 | loses 1.05x |
| batch_50 | forgers-blood | 87.475 | baseline-python-stdlib | 69.029 | loses 1.27x |
| batch_50 | forgers-python | 120.791 | baseline-python-stdlib | 69.029 | loses 1.75x |

Python interpreter floor, plainly: forgers-python pays a cold spawn of 32.662 ms median (forgers-rust: 6.419 ms) on every invocation before any work happens; small workloads are dominated by that floor.

