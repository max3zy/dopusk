#!/usr/bin/env bash
# Выпускает допущенную версию: вливает pull request и создаёт релиз с паспортом.
# Вызывается гейтом только после вердикта «допущен».
#
# Окружение: GH_TOKEN, GH_REPO, PR (номер), DOPUSK_COMMIT (допущенный коммит).
# Рядом должны лежать passport.md и passport.json.
set -euo pipefail

state=$(gh pr view "$PR" --json state,baseRefName,headRefOid \
  --jq '[.state, .baseRefName, .headRefOid] | join(" ")')
read -r pr_state base head <<< "$state"
default=$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)

if [ "$pr_state" != "OPEN" ]; then
  echo "выпуск: pull request уже $pr_state, делать нечего"; exit 0
fi
if [ "$base" != "$default" ]; then
  echo "выпуск: pull request смотрит в $base, а не в $default — это ещё не релиз"; exit 0
fi
if [ "$head" != "$DOPUSK_COMMIT" ]; then
  echo "выпуск: в ветке уже другой коммит (${head:0:8}), паспорт выдан на ${DOPUSK_COMMIT:0:8}" >&2; exit 1
fi

short=${DOPUSK_COMMIT:0:8}
# Вливаем ровно тот коммит, на который выдан паспорт.
gh pr merge "$PR" --merge --match-head-commit "$DOPUSK_COMMIT"
merged=$(gh pr view "$PR" --json mergeCommit --jq .mergeCommit.oid)
tag="release-$(date -u +%Y%m%d-%H%M)-$short"
gh release create "$tag" --target "$merged" --title "Релиз $short" --notes-file passport.md passport.md passport.json
echo "выпуск: версия $short влита и выпущена как $tag"
