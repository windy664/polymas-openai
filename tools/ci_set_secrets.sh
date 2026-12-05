#!/usr/bin/env bash
# tools/ci_set_secrets.sh —— 把本机**新鲜**的上游平台凭证推到 GitHub secrets。
#
# ⭐ 为什么需要：polymas 会话**服务端过期**比 JWT 的 exp 早得多
#   （实测 11:46 还能用，19:23 同一串 cookie 一律 401）
#   ⇒ GitHub secret 里的 cookie 只能短期有效 ⇒ 冒烟流水线报「凭证作废」时，
#     在开发机上跑一次这个脚本就行。
#
# ⚠️ 全程**不打印值**：值只走管道进 `gh secret set`。
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_SLUG="${CI_GH_REPO:-windy664/polymas-openai}"
cd "$REPO_DIR"

echo "==> 1/3 先把凭证刷到最新（cookie 文件 / sidecar）"
python3 -u polymas_openai.py --refresh-cred

echo "==> 2/3 验活（作废就让 sidecar 用浏览器换发一次）"
if ! python3 -u tools/ci_secrets.py --check; then
  echo "❌ 本机凭证也是作废的 ⇒ 先修 sidecar，别把旧值推上去" >&2
  exit 1
fi
echo

echo "==> 3/3 推 secret（值不打印）"
for k in POLYMAS_COOKIE POLYMAS_TOKEN POLYMAS_ZHSUID; do
  python3 -u tools/ci_secrets.py "$k" | gh secret set "$k" --repo "$REPO_SLUG"
  echo "    ✅ $k"
done

echo "==> 完成。冒烟流水线现在用的是这串凭证。"
