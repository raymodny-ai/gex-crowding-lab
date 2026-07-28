# 阶段四运行时运维手册

## 启动顺序

1. 确保数据管道已运行（`python -m gex_crowding.main`）
2. 启动调度器（`python -m gex_crowding.main --scheduler`）
3. 检查健康状态（`python scripts/run_live.py health`）
4. 查看系统状态（`python scripts/run_live.py status`）

## 调度依赖

| 时间 (ET) | 任务 | 依赖 |
|---|---|---|
| 17:00 | daily_pipeline | 无（先拉取原始数据） |
| 17:00 | live_signal_pipeline | daily_pipeline 完成 |
| 17:10 | daily_report | live_signal_pipeline 完成 |
| 17:15 | runtime_reconcile | daily_report 完成 |
| 每30min | health_check | 无 |

## Freeze / Unfreeze

### 自动冻结条件
- PIT 校验失败（1次即触发）
- 信号管道连续失败 2 次
- 日内模拟亏损 > 3%
- 数据陈旧 > 48 小时

### 手动冻结
```bash
python scripts/run_live.py freeze --reason manual --message "维护窗口"
```

### 解冻（需要确认码）
```bash
python scripts/run_live.py unfreeze --confirmation "CONFIRM-20260728"
```

## 故障排查

### 信号管道失败
1. 检查数据是否最新：`python scripts/run_live.py status`
2. 检查 PIT 状态：审计日志中搜索 `pit_validated`
3. 手动运行：`python scripts/run_live.py signal --date 2026-07-28`

### 状态文件损坏
1. 停止调度器
2. 检查 `data/runtime/state.json` 是否合法 JSON
3. 如需重置：删除 `state.json` 和 `equity_curve.jsonl`
4. 重启调度器

### 半日市处理
- SessionCalendar 自动识别半日市
- 半日市收盘时间 < 16:00 ET 时，信号管道时间跟随调整
- 建议半日市后仍按 17:00 ET 生成信号

## 日报生成时序
```
17:00  信号管道完成 → latest_signal 写入 state.json
17:10  日报生成器读取 state.json → 输出到 data/runtime/reports/
17:15  对账器校验 state.json ↔ equity_curve.jsonl 一致性
```
