# E 组人工评分 · `2026-11-02-G0-multi-noreview-nospec-v2`

> success = correctness=2 且 test_result=2 且 hallucination=1；hallucination_rate = 出现编造的比例（越低越好）。

| 臂 | 题数 | correctness | minimality | test_result | hallucination_rate | 成功数 | 成功率 |
|---|---:|---:|---:|---:|---:|---:|---:|
| G0 | 16 | 1.8125 | 1.9375 | 1.8125 | 0.0000 | 14 | 0.8750 |
| ALL | 16 | 1.8125 | 1.9375 | 1.8125 | 0.0000 | 14 | 0.8750 |

> 备注：G 组人工复核见 `benchmarks/results/2026-11-02-G-rubric/spotcheck.md`；`py-hard-003` 四臂均为 infra-limited，剔除后 G0/G2 0.9333、G1/G3 0.8667。正式分数已写入各 run 的 `agent_review.csv`。
