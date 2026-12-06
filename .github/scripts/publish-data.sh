#!/usr/bin/env bash
set -euo pipefail

base="${1:?Informe o SHA usado na geração dos dados}"
patch="${2:?Informe o caminho do patch de dados}"

fail() {
  printf '::error::%s\n' "$1" >&2
  exit 1
}

allowed_path() {
  [[ "$1" =~ ^(datalake/(silver|gold)/[A-Za-z0-9_-]+\.parquet|dashboard/public/data/(json/[A-Za-z0-9_-]+\.json|parquet/[A-Za-z0-9_-]+\.parquet))$ ]]
}

checkout_sha=$(git rev-parse HEAD)
checkout_status=$(git status --porcelain)
[[ "$checkout_sha" == "$base" ]] || fail "O checkout da publicação difere do SHA usado na geração."
[[ -z "$checkout_status" ]] || fail "O checkout da publicação deve estar limpo."

git fetch --no-tags origin refs/heads/main
remote_sha=$(git rev-parse FETCH_HEAD)
[[ "$remote_sha" == "$base" ]] ||
  fail "A main avançou após a geração. Dispare uma nova atualização sobre a main atual."

# Inspecione o patch antes de alterar a cópia do job que tem acesso à main.
git apply --numstat -z -- "$patch" |
  while IFS= read -r -d '' entry; do
    path="${entry#*$'\t'}"
    path="${path#*$'\t'}"
    allowed_path "$path" || fail "O patch inclui arquivo fora do escopo permitido para publicação."
  done

git apply --index -- "$patch"
if git diff --cached --quiet; then
  fail "O patch não contém dados para publicar."
elif [[ "$?" -ne 1 ]]; then
  fail "Falha ao verificar os arquivos do patch no índice."
fi

# Somente inclusões e alterações de arquivos comuns podem ser publicadas.
git diff --cached --no-renames --name-only -z |
  while IFS= read -r -d '' path; do
    if ! allowed_path "$path" || [[ "$(git ls-files --stage -- "$path")" != "100644 "* ]]; then
      fail "O patch inclui arquivo fora do escopo permitido para publicação."
    fi
  done

git -c user.name='github-actions[bot]' -c user.email='github-actions[bot]@users.noreply.github.com' \
  commit -m 'data: atualização automática de rodada (GitHub Actions)'

# O servidor também rejeita qualquer corrida ocorrida depois do fetch acima.
git push origin HEAD:refs/heads/main ||
  fail "O push foi recusado. Verifique a proteção da main ou dispare uma nova atualização se a branch avançou."
