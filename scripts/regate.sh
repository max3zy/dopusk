#!/usr/bin/env bash
# Перезапускает job «Допуск к релизу» в последнем запуске CI для коммита.
# Нужен после событий, которые меняют доказательства без нового коммита:
# человек согласовал выпуск, завершился red-team.
#
#   scripts/regate.sh --pr 7
#   scripts/regate.sh --commit <sha>
#
# Окружение: GH_TOKEN, GH_REPO.
set -euo pipefail

case "${1:-}" in
  --pr) sha=$(gh pr view "$2" --json headRefOid --jq .headRefOid) ;;
  --commit) sha=$2 ;;
  *) echo "нужно --pr НОМЕР или --commit SHA" >&2; exit 2 ;;
esac

run_id=$(gh run list --workflow ci.yml --event pull_request --commit "$sha" --limit 1 \
  --json databaseId --jq '.[0].databaseId // empty')
if [ -z "$run_id" ]; then
  echo "для коммита $sha нет запуска CI из pull request, пересверять нечего"
  exit 0
fi

# Перезапустить job можно только в завершённом запуске.
gh run watch "$run_id" > /dev/null 2>&1 || true
job_id=$(gh run view "$run_id" --json jobs --jq '.jobs[] | select(.name == "Допуск к релизу") | .databaseId')
gh run rerun "$run_id" --job "$job_id"
echo "гейт перезапущен: запуск $run_id, коммит ${sha:0:8}"
