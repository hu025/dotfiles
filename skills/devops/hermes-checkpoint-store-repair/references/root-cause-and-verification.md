# 根因与验证（2026-12-07 补充）

## 根因在 Hermes 剪枝逻辑

`pruning.py` 遍历**所有** `refs/hermes/*`，对每个跑 `git rev-list --reverse`。
任一 ref 链断就整体 `PruneError`，**中断全部项目的剪枝**。

→ 所以必须让**每个 ref 都可读**，不能只修日志里报错的那一个。

## 两个独立成因

1. `objects/pack/*.pack` 缺 `.idx` → git 读不到 pack 内任何 object
   → `git index-pack -v <pack>` 重建
2. 外部 prune 删掉了 ref 仍指向的 commit
   → 对 tip 存在的 ref 用 `commit-tree <tree> --no-gpg-sign -m <msg>`
     重建为无父 commit（保 tree / 作者日期 / 消息）
   → tip 已消失的 ref 直接 `update-ref -d`

## 验证必须用 Hermes 自己的 Pruner

不能用裸 git 验证——要跑 Hermes 实际的遍历逻辑，否则测不出「某个 ref 链断
导致全部剪枝中断」这个真实故障模式：

```python
from agent.checkpoints.pruning import Pruner
Pruner()._commits(store_dir, ref)
```

（按实际模块路径调整，`_commits` 是 Hermes 调用 `git rev-list` 的那一层。）

## store 是 bare repo

git-dir **就是** store 目录本身，没有 `.git` 子目录。所有 git 命令要带
`--git-dir`，且不能 `cd` 进去。
