# polymas-openai（Rust）

智慧树课程 AI 学伴的 OpenAI 兼容网关。**2026-12-15 起仓库只有 Rust**；
TS 实现完整归档在 `refactor/ts` 分支（含 2026-12 的 degeneration 修复）。

## 构建 / 运行

```bash
cargo build --release
# 环境变量见 ~/.config/polymas-openai/env（600）；生产由 systemd 用户单元加载
POLYMAS_RUST_HTTP=1 POLYMAS_ADDR=127.0.0.1:8403 ./target/release/polymas
curl -s http://127.0.0.1:8403/health
```

- 默认**不监听**；要起 HTTP 必须 `POLYMAS_RUST_HTTP=1`；8402 需 `POLYMAS_ALLOW_PROD_PORT=1`。
- 并发：`POLYMAS_RUST_WORKERS`（默认 1，1..16）；每个 worker 各自持有一份网关（独立课程缓存）。
- 凭证：启动时 env → cookie 文件 → sidecar 三级装载；401 时自动向 sidecar 续期。

## 测试

```bash
cargo fmt --all -- --check
cargo clippy --all-targets -- -D warnings
cargo test --all-targets          # 316 条判据
python3 tools/mut_rs.py --shard=0/8   # 变异（CI 分 8 片跑）
```

期望表在 `tools/fixtures/*.json`（已冻结；不再依赖 TS 生成器）。

## 生产

`systemctl --user status polymas-openai.service`；drop-in
`~/.config/systemd/user/polymas-openai.service.d/10-rust-gateway.conf` 指向
`target/release/polymas`。回滚到 TS：checkout `refactor/ts` 并把 drop-in 的 ExecStart
指回 `node <worktree>/src/main.ts`。
