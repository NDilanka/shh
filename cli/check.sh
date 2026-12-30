#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
blood --version
blood pkg fetch
blood test --engine native
blood check
blood lint
blood build remote.main -o build/shh
blood build remote.service.main -o build/shhd
blood build term.worker.main -o build/shh-term-worker
blood build server.main -o build/shh-host
blood build judge.main -o build/shh-judge
blood build forward.local.main -o build/exec-local
blood build files.git.main -o build/git-remote-shh
install -m 0755 build/git-remote-shh build/git-shh-push
install -m 0755 build/git-remote-shh build/shh-sync
blood build files.local.main -o build/copy-local
(cd app && blood build decisions --cdylib --target wasm32-unknown-unknown -o ../build/decisions.wasm)
python3 cli/smoke.py
