#!/bin/bash
set -euo pipefail

[[ "${DEBUG:-}" == "1" ]] && set -x

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
export REPO_ROOT

SERVICES=(server bot ai chronos sockets scheduler knowledge bench-api bench-sandbox bench-worker)
export SERVICES

DOCKERHUB_ORG="${DOCKERHUB_USERNAME:-swecc}"
export DOCKERHUB_ORG

SWARM_NETWORK="prod_swecc-network"
export SWARM_NETWORK

# SWAG upstreams use swecc_stack_<service>; Swarm service name stays e.g. server.
SWARM_STACK_NAME="${SWARM_STACK_NAME:-swecc_stack}"
export SWARM_STACK_NAME

swarm_gateway_dns() {
  echo "${SWARM_STACK_NAME}_$1"
}

# Idempotent: attach swecc_stack_* alias on prod_swecc-network (also if create lacked --network-alias).
swarm_ensure_gateway_alias() {
  local svc="$1"
  local alias
  alias="$(swarm_gateway_dns "$svc")"
  docker service update \
    --network-add "name=${SWARM_NETWORK},alias=${alias}" \
    "$svc" >/dev/null 2>&1 || true
}

# Swarm Docker config for --env-file.
# bench-api → bench-api_env (server_env copy + ORCH_* from swecc-infra sync-configs).
# Include BENCH_CORS_ORIGINS with https://mesocosm.swecc.org (and local Vite ports if needed).
# Collision rules:
#   - Shared: DB_* only (django_settings.py), plus ORCH_* for bench (config.Settings)
#   - Shared LLM keys: OPENAI_API_KEY, etc. (both may use LiteLLM)
#   - Do NOT set DJANGO_SETTINGS_MODULE in server_env/bench-api_env (bench-api overrides at boot)
swarm_env_config() {
  local svc="$1"
  case "$svc" in
    bench-api) echo "bench-api_env" ;;
    *) echo "${svc}_env" ;;
  esac
}

swarm_config_to_env_file() {
  local config_name="$1"
  local out_file="$2"
  require_cmd docker
  require_cmd python3
  docker config inspect "$config_name" --format '{{json .Spec.Data}}' \
    | python3 -c "import sys, json, base64; sys.stdout.buffer.write(base64.b64decode(json.load(sys.stdin)))" \
    >"$out_file" || die "Failed to read Docker config: $config_name"
  [[ -s "$out_file" ]] || die "Docker config $config_name is empty"
}

# [[ ... ]] && cmd under set -e exits when the test is false — use if/fi instead.
_SWARM_XTRACE_SUSPENDED=0

swarm_suspend_xtrace() {
  _SWARM_XTRACE_SUSPENDED=0
  if [[ $- == *x* ]]; then
    _SWARM_XTRACE_SUSPENDED=1
    set +x
  fi
}

swarm_resume_xtrace() {
  if [[ "${_SWARM_XTRACE_SUSPENDED}" -eq 1 ]]; then
    set -x
    _SWARM_XTRACE_SUSPENDED=0
  fi
}

# docker service update --env-file is unreliable on existing services; use --env-rm/--env-add.
# Swarm services accumulate duplicate env keys across deploys; strip before re-adding.
swarm_service_update_with_env() {
  local svc="$1"
  local env_file="$2"
  shift 2
  local -a update_args=("$@")
  local -a env_rm=()
  local -a env_add=()
  local deduped line key dup_count i current_env

  [[ -f "$env_file" ]] || die "env file not found: $env_file"

  deduped="$(mktemp)"
  python3 - "$env_file" "$deduped" <<'PY'
import sys
from pathlib import Path

order: list[str] = []
vals: dict[str, str] = {}
for raw in Path(sys.argv[1]).read_text().splitlines():
    line = raw.rstrip("\r").strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, _, value = line.partition("=")
    if key not in vals:
        order.append(key)
    vals[key] = value
Path(sys.argv[2]).write_text(
    "\n".join(f"{key}={vals[key]}" for key in order) + ("\n" if order else "")
)
PY

  current_env="$(docker service inspect "$svc" --format '{{range .Spec.TaskTemplate.ContainerSpec.Env}}{{println .}}{{end}}' 2>/dev/null || true)"

  swarm_suspend_xtrace
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" != *"="* ]] && continue
    key="${line%%=*}"
    dup_count="$(printf '%s\n' "$current_env" | grep -c "^${key}=" || true)"
    for ((i = 0; i < dup_count; i++)); do
      env_rm+=(--env-rm "$key")
    done
    env_add+=(--env-add "$line")
  done <"$deduped"
  rm -f "$deduped"

  if [[ ${#env_add[@]} -eq 0 ]]; then
    swarm_resume_xtrace
    die "no env entries in $env_file"
  fi

  if [[ "$svc" == "knowledge" ]]; then
    # One update, so the new image never runs with the old env.
    swarm_service_update_detached "$svc" "${update_args[@]}" "${env_rm[@]}" "${env_add[@]}"
    swarm_resume_xtrace
    return 0
  fi

  # Image/resources first so a failed env sync does not block the rollout entirely.
  if ((${#update_args[@]} > 0)); then
    swarm_service_update_detached "$svc" "${update_args[@]}"
  fi
  if ((${#env_rm[@]} > 0)); then
    swarm_service_update_flags_in_batches "$svc" "${env_rm[@]}"
  fi
  if ((${#env_add[@]} > 0)); then
    swarm_service_update_flags_in_batches "$svc" "${env_add[@]}"
  fi
  swarm_resume_xtrace
}

# When bench-api_env / bench-worker_env include Rabbit creds, turn on ORCH MQ (config
# often has BENCH_RABBIT_* but omits ORCH_MQ_ENABLED=1).
swarm_apply_bench_mq_if_configured() {
  local svc="$1"
  local env_file="$2"
  local rabbit_user rabbit_pass mq_val

  [[ "$svc" == "bench-api" || "$svc" == "bench-worker" ]] || return 0
  [[ -f "$env_file" ]] || return 0

  rabbit_user="$(grep -E '^BENCH_RABBIT_USER=' "$env_file" | tail -1 | cut -d= -f2- || true)"
  rabbit_pass="$(grep -E '^BENCH_RABBIT_PASS=' "$env_file" | tail -1 | cut -d= -f2- || true)"
  if [[ -z "$rabbit_user" || -z "$rabbit_pass" ]]; then
    log WARN "BENCH_RABBIT_* missing in env file for ${svc}; ORCH MQ stays off"
    return 0
  fi

  mq_val="$(grep -E '^ORCH_MQ_ENABLED=' "$env_file" | tail -1 | cut -d= -f2- || true)"
  case "${mq_val,,}" in
    1|true|yes|on) ;;
    *)
      log INFO "Enabling ORCH MQ on ${svc} (BENCH_RABBIT_* present; ORCH_MQ_ENABLED was '${mq_val:-unset}')"
      swarm_force_env_var "$svc" "ORCH_MQ_ENABLED" "1"
      ;;
  esac

  if [[ "$svc" == "bench-worker" ]]; then
    local consume_val
    consume_val="$(grep -E '^ORCH_MQ_CONSUME_RUNS=' "$env_file" | tail -1 | cut -d= -f2- || true)"
    case "${consume_val,,}" in
      1|true|yes|on) ;;
      *)
        log INFO "Enabling run consumption on bench-worker (ORCH_MQ_CONSUME_RUNS=1)"
        swarm_force_env_var "$svc" "ORCH_MQ_CONSUME_RUNS" "1"
        ;;
    esac
  fi
}

# Optional diagnostic: curl /health via overlay DNS from a one-shot container.
# Not used as a deploy gate — swecc_stack_* may be unreachable until infra/SWAG
# wiring is done, and start-first rollouts are not ready in ~3s.
swarm_curl_bench_health() {
  local host url body attempt
  docker pull curlimages/curl:8.5.0 -q >/dev/null 2>&1 || true
  for host in "$(swarm_gateway_dns bench-api)" "bench-api"; do
    url="http://${host}:8000/health"
    log INFO "Probing ${url} on ${SWARM_NETWORK} (up to 60s)"
    for attempt in $(seq 1 12); do
      if body="$(docker run --rm --network "$SWARM_NETWORK" curlimages/curl:8.5.0 \
        -fsS --max-time 10 "$url" 2>/dev/null)"; then
        log INFO "Bench health OK (${host}, attempt ${attempt}): ${body}"
        return 0
      fi
      sleep 5
    done
    log WARN "No response from ${url} after 60s"
  done
  log ERROR "Bench health probe failed on ${SWARM_NETWORK}"
  return 1
}

# Remove every duplicate KEY entry, then set KEY=value (separate updates per key).
swarm_force_env_var() {
  local svc="$1"
  local key="$2"
  local value="$3"
  swarm_suspend_xtrace
  while docker service inspect "$svc" --format '{{range .Spec.TaskTemplate.ContainerSpec.Env}}{{println .}}{{end}}' \
    | grep -q "^${key}="; do
    docker service update --detach --env-rm "$key" "$svc" \
      || die "Failed to --env-rm ${key} on ${svc}"
  done

  docker service update --detach --env-add "${key}=${value}" "$svc" \
    || die "Failed to --env-add ${key} on ${svc}"
  swarm_resume_xtrace
}

# Apply Django migrations before rolling the server service. Uses the same
# image and env as production; does not depend on the swarm service CMD (older
# services may still override the image entrypoint with gunicorn-only).
swarm_run_django_migrate() {
  local image="$1"
  local env_file="$2"

  [[ -f "$env_file" ]] || die "env file not found: $env_file"

  log INFO "Running Django migrate (one-shot) on ${SWARM_NETWORK}"
  docker run --rm \
    --network "$SWARM_NETWORK" \
    --env-file "$env_file" \
    "$image" \
    python manage.py migrate --noinput
}

if [[ -t 1 ]]; then
  RED='\033[0;31m'
  GREEN='\033[0;32m'
  YELLOW='\033[0;33m'
  BLUE='\033[0;34m'
  NC='\033[0m'
else
  RED='' GREEN='' YELLOW='' BLUE='' NC=''
fi

log() {
  local level="${1:-INFO}"
  shift
  local msg="$*"
  local timestamp
  timestamp="$(date '+%Y-%m-%d %H:%M:%S')"

  case "$level" in
    INFO)  echo -e "${BLUE}[${timestamp}]${NC} ${GREEN}INFO${NC}  $msg" ;;
    WARN)  echo -e "${BLUE}[${timestamp}]${NC} ${YELLOW}WARN${NC}  $msg" >&2 ;;
    ERROR) echo -e "${BLUE}[${timestamp}]${NC} ${RED}ERROR${NC} $msg" >&2 ;;
    DEBUG) [[ "${DEBUG:-}" == "1" ]] && echo -e "${BLUE}[${timestamp}]${NC} DEBUG $msg" ;;
    *)     echo -e "${BLUE}[${timestamp}]${NC} $level $msg" ;;
  esac
}

die() {
  log ERROR "$@"
  exit 1
}

validate_service() {
  local svc="$1"
  for s in "${SERVICES[@]}"; do
    [[ "$s" == "$svc" ]] && return 0
  done
  die "Unknown service: $svc. Valid services: ${SERVICES[*]}"
}

service_dir() {
  local svc="$1"
  case "$svc" in
    bench-*)
      echo "${REPO_ROOT}/services/bench/${svc#bench-}"
      ;;
    *)
      echo "${REPO_ROOT}/services/${svc}"
      ;;
  esac
}

# Where docker build should run from. For most services this is the same as
# service_dir; for bench-sandbox it's services/bench/ so the Dockerfile can
# COPY common/; bench-api and bench-worker use services/ so they can also
# COPY server/server/bench/ (Django app).
build_context() {
  local svc="$1"
  case "$svc" in
    bench-api|sockets)
      echo "${REPO_ROOT}"
      ;;
    bench-worker)
      echo "${REPO_ROOT}/services"
      ;;
    bench-*)
      echo "${REPO_ROOT}/services/bench"
      ;;
    *)
      echo "${REPO_ROOT}/services/${svc}"
      ;;
  esac
}

# Path to the Dockerfile, relative to build_context.
build_dockerfile() {
  local svc="$1"
  case "$svc" in
    bench-api)
      echo "services/bench/api/Dockerfile"
      ;;
    sockets)
      echo "services/sockets/Dockerfile"
      ;;
    bench-worker)
      echo "bench/worker/Dockerfile"
      ;;
    bench-*)
      echo "${svc#bench-}/Dockerfile"
      ;;
    *)
      echo "Dockerfile"
      ;;
  esac
}

docker_image() {
  local svc="$1"
  local tag="${2:-latest}"
  echo "${DOCKERHUB_ORG}/swecc-${svc}:${tag}"
}

get_resource_limits() {
  local svc="$1"
  case "$svc" in
    bench-sandbox)
      echo "CPU_LIMIT=0.5 MEMORY_LIMIT=1G CPU_RESERVE=0.2 MEMORY_RESERVE=512M"
      ;;
    bench-api)
      echo "CPU_LIMIT=0.5 MEMORY_LIMIT=786M CPU_RESERVE=0.2 MEMORY_RESERVE=256M"
      ;;
    server)
      echo "CPU_LIMIT=0.5 MEMORY_LIMIT=512M CPU_RESERVE=0.2 MEMORY_RESERVE=256M"
      ;;
    scheduler)
      echo "CPU_LIMIT=0.01 MEMORY_LIMIT=64M CPU_RESERVE=0.01 MEMORY_RESERVE=32M"
      ;;
    knowledge)
      # A static Go binary: about 2 MB idle, under 10 MB under load.
      echo "CPU_LIMIT=0.3 MEMORY_LIMIT=64M CPU_RESERVE=0.05 MEMORY_RESERVE=16M"
      ;;
    *)
      echo "CPU_LIMIT=0.3 MEMORY_LIMIT=256M CPU_RESERVE=0.1 MEMORY_RESERVE=128M"
      ;;
  esac
}

require_cmd() {
  local cmd="$1"
  command -v "$cmd" &>/dev/null || die "Required command not found: $cmd"
}

is_github_actions() {
  [[ "${GITHUB_ACTIONS:-}" == "true" ]]
}

git_sha() {
  git -C "${REPO_ROOT}" rev-parse --short HEAD
}

git_sha_full() {
  git -C "${REPO_ROOT}" rev-parse HEAD
}

is_main_branch() {
  local branch
  branch="$(git -C "${REPO_ROOT}" rev-parse --abbrev-ref HEAD)"
  [[ "$branch" == "main" || "$branch" == "master" ]]
}

# True when the swarm has a single worker (typical prod EC2); start-first rollouts
# need 2× memory reservations and often fail with "insufficient resources".
swarm_is_single_node() {
  local nodes
  nodes="$(docker node ls -q 2>/dev/null | wc -l | tr -d ' ')"
  [[ "${nodes:-0}" -le 1 ]]
}

# stop-first on single-node for memory-heavy services; start-first elsewhere when safe.
swarm_update_order_for_service() {
  local svc="$1"
  case "$svc" in
    bench-sandbox|server)
      echo "stop-first"
      ;;
    knowledge)
      # Two consumers on the capture queue could apply a message after its author's opt-out.
      echo "stop-first"
      ;;
    bench-api|bench-worker)
      if swarm_is_single_node; then
        echo "stop-first"
      else
        echo "start-first"
      fi
      ;;
    *)
      echo "start-first"
      ;;
  esac
}

# Recover services left with no running tasks (e.g. after a failed stop-first rollout).
swarm_recover_if_no_running_tasks() {
  local svc="$1"
  local running_ps want_replicas running_status task_rows

  running_ps="$(docker service ps "$svc" --filter "desired-state=running" --format '{{.CurrentState}}' \
    | grep -c '^Running' || true)"
  task_rows="$(docker service ps "$svc" --format '{{.ID}}' 2>/dev/null | wc -l | tr -d ' ')"
  want_replicas="$(docker service inspect "$svc" --format '{{if .Spec.Mode.Replicated}}{{.Spec.Mode.Replicated.Replicas}}{{else}}1{{end}}' 2>/dev/null)" || want_replicas="1"
  running_status="$(docker service inspect "$svc" --format '{{.ServiceStatus.RunningTasks}}' 2>/dev/null)" || running_status=""

  if [[ "${want_replicas:-0}" -lt 1 ]]; then
    log WARN "Service $svc has replica count 0; scaling to 1"
    docker service scale "$svc=1" || die "Failed to scale service $svc to 1"
    want_replicas=1
  fi

  if [[ "${task_rows:-0}" -eq 0 ]] \
    || [[ -n "$running_status" && "$running_status" -lt "${want_replicas:-1}" ]] \
    || [[ "$running_ps" -lt "${want_replicas:-1}" ]]; then
    log WARN "Service $svc has ${running_ps}/${want_replicas} running tasks; forcing reschedule"
    docker service update --force --detach "$svc" || die "Failed to force-recover service $svc"
    wait_for_service "$svc" 90
  fi
}

# Remove leftover *-staging services from failed deploys (frees Swarm memory reservations).
swarm_remove_orphan_staging_services() {
  local name rm_wait
  while IFS= read -r name; do
    [[ -z "$name" ]] && continue
    log WARN "Removing orphaned staging service: $name"
    docker service rm "$name" 2>/dev/null || true
    rm_wait=0
    while docker service inspect "$name" &>/dev/null && [[ $rm_wait -lt 30 ]]; do
      sleep 1
      rm_wait=$((rm_wait + 1))
    done
  done < <(docker service ls --format '{{.Name}}' 2>/dev/null | grep -E -- '-staging$' || true)
}

# Print task states when a swarm service fails to converge (scheduling, OOM, etc.).
swarm_dump_service_tasks() {
  local svc="$1"
  log WARN "Task status for $svc:"
  docker service ps "$svc" --no-trunc 2>/dev/null || true
}

# Fail fast when Swarm cannot place tasks (common on single-node bench-sandbox deploys).
swarm_check_service_scheduling_failure() {
  local svc="$1"
  local err

  err="$(docker service ps "$svc" --no-trunc --format '{{.Error}}' 2>/dev/null \
    | grep -iE 'insufficient resources|no suitable node' | head -1 || true)"
  if [[ -z "$err" ]]; then
    err="$(docker service ps "$svc" --no-trunc --format '{{.CurrentState}} {{.Error}}' 2>/dev/null \
      | grep -iE 'insufficient resources|no suitable node' | head -1 || true)"
  fi
  if [[ -n "$err" ]]; then
    swarm_dump_service_tasks "$svc"
    die "Service $svc cannot be scheduled: $err"
  fi

  if docker service ps "$svc" --filter "desired-state=running" --format "{{.CurrentState}}" \
    2>/dev/null | grep -qE 'Rejected|Failed'; then
    swarm_dump_service_tasks "$svc"
    die "Service $svc has failed or rejected tasks"
  fi
}

# After a failed start-first rollout, Swarm can leave extra running tasks on one node.
swarm_reconcile_extra_running_tasks() {
  local svc="$1"
  local running_ps want_replicas
  running_ps="$(docker service ps "$svc" --filter "desired-state=running" --format '{{.CurrentState}}' \
    | grep -c '^Running' || true)"
  want_replicas="$(docker service inspect "$svc" --format '{{if .Spec.Mode.Replicated}}{{.Spec.Mode.Replicated.Replicas}}{{else}}1{{end}}' 2>/dev/null)" || want_replicas="1"
  if [[ "$running_ps" -gt "$want_replicas" ]]; then
    log WARN "Service $svc has ${running_ps} running tasks (want ${want_replicas}); forcing reconcile"
    docker service update --force --update-order stop-first --detach "$svc" \
      || die "Failed to reconcile extra tasks on $svc"
    wait_for_service "$svc" 120
  fi
}

wait_for_service() {
  local svc="$1"
  local max_attempts="${2:-30}"
  local attempt=0
  local state

  log INFO "Waiting for service $svc to be healthy..."
  while [[ $attempt -lt $max_attempts ]]; do
    swarm_check_service_scheduling_failure "$svc"
    if docker service ps "$svc" --filter "desired-state=running" --format "{{.CurrentState}}" \
      | grep -q "Running"; then
      log INFO "Service $svc is healthy"
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 2
  done

  swarm_dump_service_tasks "$svc"
  die "Service $svc failed to become healthy after $max_attempts attempts"
}

# Wait for a detached service update to reach a stable running replica set.
wait_for_service_rollout() {
  local svc="$1"
  local timeout_sec="${2:-${DEPLOY_ROLLOUT_TIMEOUT_SEC:-600}}"
  local elapsed=0
  local running desired

  log INFO "Waiting for rollout of $svc (timeout ${timeout_sec}s)..."
  while [[ $elapsed -lt $timeout_sec ]]; do
    swarm_check_service_scheduling_failure "$svc"

    # Use service inspect (not `docker service ls --filter name=^svc$` — anchors are
    # literal substrings in Swarm filters, so replica checks never matched).
    local update_state running_ps want_replicas
    update_state="$(docker service inspect "$svc" --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' 2>/dev/null)" || update_state=""
    if [[ "$update_state" == "completed" ]]; then
      log INFO "Service $svc rollout complete (update status: completed)"
      return 0
    fi

    running="$(docker service inspect "$svc" --format '{{.ServiceStatus.RunningTasks}}' 2>/dev/null)" || running=""
    desired="$(docker service inspect "$svc" --format '{{.ServiceStatus.DesiredTasks}}' 2>/dev/null)" || desired=""

    if [[ -n "$running" && -n "$desired" && "$desired" -gt 0 && "$running" == "$desired" ]]; then
      if docker service ps "$svc" --filter "desired-state=running" --format "{{.CurrentState}}" \
        | grep -q "Running"; then
        log INFO "Service $svc rollout complete (${running}/${desired} tasks running)"
        return 0
      fi
    fi

    running_ps="$(docker service ps "$svc" --filter "desired-state=running" --format '{{.CurrentState}}' \
      | grep -c '^Running' || true)"
    want_replicas="$(docker service inspect "$svc" --format '{{if .Spec.Mode.Replicated}}{{.Spec.Mode.Replicated.Replicas}}{{else}}1{{end}}' 2>/dev/null)" || want_replicas="1"
    if [[ "$running_ps" -eq "$want_replicas" && "$running_ps" -gt 0 ]]; then
      log INFO "Service $svc rollout complete (${running_ps}/${want_replicas} tasks running via service ps)"
      return 0
    fi

    sleep 5
    elapsed=$((elapsed + 5))
  done

  swarm_dump_service_tasks "$svc"
  die "Service $svc rollout timed out after ${timeout_sec}s"
}

# Wait for Swarm's verdict on an update. A rolled-back service has running tasks too, so
# counting them (as wait_for_service_rollout does) would report the failed release as deployed.
wait_for_service_update_verdict() {
  local svc="$1"
  local timeout_sec="${2:-${DEPLOY_ROLLOUT_TIMEOUT_SEC:-600}}"
  local elapsed=0
  local update_state

  log INFO "Waiting for the update of $svc to finish (timeout ${timeout_sec}s)..."
  while [[ $elapsed -lt $timeout_sec ]]; do
    update_state="$(docker service inspect "$svc" --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' 2>/dev/null)" || update_state=""
    case "$update_state" in
      completed)
        log INFO "Service $svc update completed"
        return 0
        ;;
      paused|rollback_*)
        swarm_dump_service_tasks "$svc"
        die "Service $svc update failed (update status: ${update_state})"
        ;;
      "")
        # Swarm records no status when there was no task to replace; wait_for_service checks it.
        if [[ $elapsed -ge 15 ]]; then
          return 0
        fi
        ;;
    esac
    sleep 3
    elapsed=$((elapsed + 3))
  done

  swarm_dump_service_tasks "$svc"
  die "Service $svc update timed out after ${timeout_sec}s"
}

# Create a service without blocking on the first task (CLI can spin for 15+ min otherwise).
swarm_service_create_detached() {
  docker service create --detach "$@"
}

# Apply a service update without blocking indefinitely on swarm convergence.
swarm_service_update_detached() {
  local svc="$1"
  shift
  local attempt=1 max_attempts=6 out

  while [[ $attempt -le $max_attempts ]]; do
    if out="$(docker service update --detach "$@" "$svc" 2>&1)"; then
      if [[ "${DEBUG:-}" == "1" && -n "$out" ]]; then
        log DEBUG "$out"
      fi
      return 0
    fi
    if [[ "$out" == *"update is in progress"* ]] \
      || [[ "$out" == *"already being updated"* ]] \
      || [[ "$out" == *"is already being updated"* ]]; then
      log WARN "Service ${svc} update in progress (attempt ${attempt}/${max_attempts}); retrying in 10s"
      sleep 10
      attempt=$((attempt + 1))
      continue
    fi
    die "docker service update failed for ${svc}: ${out}"
  done
  die "docker service update failed for ${svc} after ${max_attempts} attempts: ${out}"
}

# docker service update rejects very large flag lists (duplicate --env-rm from past deploys).
swarm_service_update_flags_in_batches() {
  local svc="$1"
  shift
  local -a flags=("$@")
  local batch_size="${SWARM_UPDATE_ENV_BATCH_SIZE:-48}"
  local i

  if (( ${#flags[@]} == 0 )); then
    return 0
  fi

  for ((i = 0; i < ${#flags[@]}; i += batch_size)); do
    swarm_service_update_detached "$svc" "${flags[@]:i:batch_size}"
  done
}
