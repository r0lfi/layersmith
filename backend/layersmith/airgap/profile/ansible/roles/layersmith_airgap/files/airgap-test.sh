#!/usr/bin/env bash
# LayerSmith AIRGAP-STRICT network test.
#
#   sudo airgap-test.sh [--phase initial|after-reload|after-reboot|manual] [--conf FILE] [--out DIR]
#                       [--skip-startup] [--timeout SECONDS]
#
# Tests, from the host and from inside every container network of the deployment (rootful and
# rootless, IPv4 and IPv6), that unauthorised egress is blocked BY THIS HOST'S FIREWALL and that
# the approved internal connections work. A failed connection alone is never taken as proof:
#
#   BLOCKED   the probe's packets to that address and port were counted before this host's
#             firewall and not after it (table lsag_evidence, counters only, removed at the end).
#             The deny rule's counter is no evidence: it also counts every other process's traffic;
#   NO-ROUTE  no packet was seen (typically IPv6 without a global route): nothing left,
#             but the firewall rule was not exercised - a warning, not proof;
#   DNS-FAIL  a name did not resolve: not firewall evidence either;
#   UNPROVEN  packets passed this host's firewall and were stopped further on, or no packet was
#             seen at all - a failure, because the local policy was not shown to work;
#   OPEN      the connection or an answer got through.
#
# Writes AIRGAP-TEST-REPORT.txt and results.tsv to --out (default
# /var/lib/layersmith-airgap/reports/<time>-<phase>/) and links it as .../reports/latest.
# Exit 0: PASS or PASS_WITH_WARNINGS. 1: FAIL. 2: INCOMPLETE (a test could not run). 64: usage.
#
# Needs root (nsenter, nft, journalctl, podman for every user). Uses only bash, coreutils, util-linux,
# nft, journalctl, podman and curl; no packages are installed and nothing is downloaded.

set -uo pipefail
export LC_ALL=C

CONF=/etc/layersmith-airgap/airgap-test.conf
PHASE=manual
OUT=""
SKIP_STARTUP=0
TIMEOUT=4
SELF=$(readlink -f "$0")

# ------------------------------------------------------------------- probes
# Run inside a network namespace (nsenter -n) as "$SELF __probe ...": the file system stays the host's.

probe() {
    local kind=$1; shift
    case $kind in
        tcp)  # tcp ADDR PORT -> CONNECTED | REFUSED | TIMEOUT | NO-ROUTE:<msg> | ERROR:<msg>
            local addr=$1 port=$2 err
            err=$(timeout "$TIMEOUT" bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$addr" "$port" 2>&1 >/dev/null)
            case $? in
                0) echo CONNECTED ;;
                124) echo TIMEOUT ;;
                *) case $err in
                       *"refused"*) echo REFUSED ;;
                       *"unreachable"*|*"No route"*|*"Cannot assign"*) echo "NO-ROUTE:${err##*: }" ;;
                       *) echo "ERROR:${err##*: }" ;;
                   esac ;;
            esac ;;
        dns)  # dns SERVER PROTO NAME -> ANSWER | TIMEOUT | NO-ROUTE | ... (any reply counts as an answer)
            local server=$1 proto=$2 name=$3 query label
            query='\x4c\x53\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00'
            IFS=. read -ra labels <<<"${name%.}"
            for label in "${labels[@]}"; do query+=$(printf '\\x%02x' "${#label}")$label; done
            query+='\x00\x00\x01\x00\x01'
            if [ "$proto" = tcp ]; then
                local len; len=$(printf "$query" | wc -c)
                query=$(printf '\\x%02x\\x%02x' $((len >> 8)) $((len & 255)))$query
            fi
            local out
            out=$(timeout "$TIMEOUT" bash -c '
                exec 3<>"/dev/$1/$0/53" || exit 3
                printf "$2" >&3
                IFS= read -r -t "$3" -N 1 reply <&3 && exit 0 || exit 4' \
                "$server" "$proto" "$query" "$((TIMEOUT - 1))" 2>&1)
            case $? in
                0) echo ANSWER ;;
                124|4) echo TIMEOUT ;;
                *) case $out in
                       *"refused"*) echo REFUSED ;;
                       *"unreachable"*|*"No route"*) echo "NO-ROUTE:${out##*: }" ;;
                       *) echo "ERROR:${out##*: }" ;;
                   esac ;;
            esac ;;
        ntp)  # ntp ADDR -> ANSWER | TIMEOUT | ...  (UDP 123, a real client request)
            local addr=$1 out
            out=$(timeout "$TIMEOUT" bash -c '
                exec 3<>"/dev/udp/$0/123" || exit 3
                printf "\x1b%047d" 0 | tr 0 "\000" >&3
                IFS= read -r -t "$1" -N 1 reply <&3 && exit 0 || exit 4' "$addr" "$((TIMEOUT - 1))" 2>&1)
            case $? in
                0) echo ANSWER ;;
                124|4) echo TIMEOUT ;;
                *) case $out in
                       *"unreachable"*|*"No route"*) echo "NO-ROUTE:${out##*: }" ;;
                       *) echo "ERROR:${out##*: }" ;;
                   esac ;;
            esac ;;
        http)  # http URL -> HTTP:<code> | DNS-FAIL | TIMEOUT | REFUSED | NO-ROUTE | ERROR:<curl exit>
            local url=$1 resolve=${2:-} code rc
            code=$(curl -sS -o /dev/null -w '%{http_code}' --noproxy '*' --connect-timeout "$TIMEOUT" \
                        -m $((TIMEOUT + 2)) -k ${resolve:+--resolve "$resolve"} "$url" 2>/tmp/.lsag-curl.$$)
            rc=$?
            local err; err=$(cat /tmp/.lsag-curl.$$ 2>/dev/null); rm -f /tmp/.lsag-curl.$$
            case $rc in
                0) echo "HTTP:$code" ;;
                6) echo DNS-FAIL ;;
                28) echo TIMEOUT ;;
                7) case $err in
                       *"refused"*) echo REFUSED ;;
                       *"unreachable"*|*"No route"*|*"after 0 ms"*) echo "NO-ROUTE:curl 7" ;;
                       *) echo "TIMEOUT" ;;
                   esac ;;
                35|51|52|53|54|56|58|59|60|77|83|90|91) echo "HTTP:tls" ;;  # it reached a TLS server
                *) echo "ERROR:curl $rc" ;;
            esac ;;
        resolve)  # resolve NAME -> first address or DNS-FAIL (the host's resolver configuration)
            local addr; addr=$(getent ahosts "$1" 2>/dev/null | awk 'NR==1{print $1}')
            echo "${addr:-DNS-FAIL}" ;;
    esac
}

if [ "${1:-}" = __probe ]; then
    shift; TIMEOUT=${LSAG_TIMEOUT:-4}; probe "$@"; exit 0
fi

# ------------------------------------------------------------------ options

while [ $# -gt 0 ]; do
    case $1 in
        --phase) PHASE=$2; shift 2 ;;
        --conf) CONF=$2; shift 2 ;;
        --out) OUT=$2; shift 2 ;;
        --skip-startup) SKIP_STARTUP=1; shift ;;
        --timeout) TIMEOUT=$2; shift 2 ;;
        -h|--help) sed -n '2,28p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 64 ;;
    esac
done
case $PHASE in initial|after-reload|after-reboot|manual) ;; *) echo "bad --phase" >&2; exit 64 ;; esac
[ "$(id -u)" = 0 ] || { echo "airgap-test.sh must run as root (nsenter, nft, journalctl)." >&2; exit 64; }
[ -r "$CONF" ] || { echo "missing $CONF (written by the layersmith_airgap Ansible role)" >&2; exit 64; }

# Defaults, then the generated configuration.
DEPLOYMENT=unknown; BACKEND=firewalld; LOG_PREFIX=LAYERSMITH-EGRESS; ACTION=DROP; NFT_TABLE=layersmith_airgap
DNS_SERVERS=(); EXTERNAL_V4=(); EXTERNAL_V6=(); EXTERNAL_NAMES=(); CONTAINER_NETWORKS=(); ALLOWED_TESTS=()
EXCEPTIONS=(); BLOCKED_INTERNAL=(); STARTUP_CONTAINERS=(); STARTUP_SECONDS=60; POLICIES=(); POLICY_FILE=""; LOG_FILE=""
STATE_DIR=/var/lib/layersmith-airgap
# shellcheck source=/dev/null
. "$CONF"

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=${OUT:-$STATE_DIR/reports/$STAMP-$PHASE}
mkdir -p "$OUT" || exit 2
RESULTS=$OUT/results.tsv
REPORT=$OUT/AIRGAP-TEST-REPORT.txt
: >"$RESULTS"
START_EPOCH=$(date +%s)
DENY="$LOG_PREFIX-$ACTION"
PROBE_PODS=()
EVIDENCE_TABLE=lsag_evidence

cleanup() {
    local entry user name
    for entry in "${PROBE_PODS[@]}"; do
        user=${entry%%|*}; name=${entry#*|}
        as_user "$user" podman pod rm -f -t 0 "$name" >/dev/null 2>&1
    done
    nft delete table inet "$EVIDENCE_TABLE" 2>/dev/null
}
trap cleanup EXIT

say() { printf '%s\n' "$*" >&2; }

# record ID CONTEXT FAMILY TARGET EXPECTED ACTUAL EVIDENCE RESULT
record() {
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$@" >>"$RESULTS"
    printf '  %-6s %-24s %-4s %-34s %-8s %-10s %s\n' "$8" "$2" "$3" "$4" "$5" "$6" "$7" >&2
}

as_user() {  # as_user USER|root CMD...
    local user=$1; shift
    if [ "$user" = root ]; then "$@"; return; fi
    local uid; uid=$(id -u "$user" 2>/dev/null) || return 1
    # cd /: the caller's working directory (Ansible's, a home directory) is not readable by USER.
    (cd / && runuser -u "$user" -- env XDG_RUNTIME_DIR="/run/user/$uid" HOME="$(getent passwd "$user" | cut -d: -f6)" "$@")
}

# --------------------------------------------------------------- evidence

# Sum of the packets counted by the deny rules (both segments): the counter on the rule right after
# the deny log rule (firewalld with NftablesCounters=yes, and the nftables backend alike).
deny_packets() {
    local table=firewalld; [ "$BACKEND" = firewalld ] || table=$NFT_TABLE
    nft list table inet "$table" 2>/dev/null | awk -v p="log prefix \"$DENY rid:" '
        found { if (match($0, /counter packets [0-9]+/)) { split(substr($0, RSTART, RLENGTH), a, " "); s += a[3] } found = 0 }
        index($0, p) { found = 1 }
        END { print s + 0 }'
}

# Evidence for one probe. Counters only (no verdict), before (-400) and after (+400) every firewall
# on the hook, for exactly this destination: unaffected by other traffic or by the log's rate limit.
evidence_open() {
    nft delete table inet "$EVIDENCE_TABLE" 2>/dev/null
    nft -f - <<EOF
table inet $EVIDENCE_TABLE {
    chain first_out { type filter hook output priority -400; policy accept; }
    chain last_out { type filter hook output priority 400; policy accept; }
    chain first_fwd { type filter hook forward priority -400; policy accept; }
    chain last_fwd { type filter hook forward priority 400; policy accept; }
}
EOF
}

evidence_arm() {  # evidence_arm ADDR PORT
    local fam=ip chain; [[ $1 == *:* ]] && fam=ip6
    for chain in first_out last_out first_fwd last_fwd; do
        printf 'flush chain inet %s %s\nadd rule inet %s %s %s daddr %s th dport %s counter\n' \
            "$EVIDENCE_TABLE" "$chain" "$EVIDENCE_TABLE" "$chain" "$fam" "$1" "$2"
    done | nft -f - 2>/dev/null
}

evidence_read() {  # prints: FIRST LAST (packets seen before and after the firewalls), nothing on failure
    nft list table inet "$EVIDENCE_TABLE" 2>/dev/null | awk '
        /chain first_/ { w = "first" } /chain last_/ { w = "last" }
        match($0, /counter packets [0-9]+/) { split(substr($0, RSTART, RLENGTH), a, " "); n[w] += a[3] }
        END { if (NR) print n["first"] + 0, n["last"] + 0 }'
}

# blocked_verdict ACTUAL FIRST LAST: prints RESULT<tab>EVIDENCE for a connection that must be blocked.
blocked_verdict() {
    local actual=$1 first=${2:-} last=${3:-}
    case $actual in
        CONNECTED|ANSWER|HTTP:*) printf 'FAIL\tegress is open: %s\n' "$actual"; return ;;
        DNS-FAIL) printf 'PASS\tname does not resolve (not firewall evidence; the IP tests cover the path)\n'; return ;;
    esac
    if [ -z "$first" ] || [ -z "$last" ]; then
        printf 'INCOMPLETE\tthe evidence counters could not be read\n'
    elif [ "$first" -gt 0 ] && [ "$last" -eq 0 ]; then
        printf 'PASS\tblocked on this host: %s packets before the firewall, 0 after\n' "$first"
    elif [ "$last" -gt 0 ]; then
        printf 'FAIL\tUNPROVEN: %s, but %s packets passed this host'"'"'s firewall\n' "$actual" "$last"
    elif [[ $actual == NO-ROUTE* ]]; then
        printf 'WARN\tno route (%s); no packet left, the firewall rule was not exercised\n' "${actual#NO-ROUTE:}"
    else
        printf 'FAIL\tUNPROVEN: %s, and no packet was seen on this host\n' "$actual"
    fi
}

# Log lines of blocked packets since SINCE (epoch) to ADDR [PORT]; prints the count.
log_hits() {
    local since=$1 addr=$2 port=${3:-}
    journalctl -k -q --no-pager --since "@$since" --grep "$LOG_PREFIX-(DROP|REJECT)" -o cat 2>/dev/null |
        awk -v a="DST=$addr " -v p="DPT=$port " 'index($0, a) && (p == "DPT= " || index($0, p)) { n++ } END { print n + 0 }'
}

# --------------------------------------------------------------- contexts
# A context is where a probe runs: host, or the network namespace of a probe pod on a container
# network. Probe pods use podman's infra (pause) container, which podman builds locally - nothing is
# pulled. CTX_PID[name] is the namespace's process, or empty for the host.

declare -A CTX_PID CTX_DESC CTX_V6
CONTEXTS=(host)
CTX_PID[host]=""; CTX_DESC[host]="the host itself"; CTX_V6[host]=1

open_context() {  # open_context NAME MODE USER NETWORK
    local name=$1 mode=$2 user=$3 net=$4 pod="lsag-probe-$$-${#PROBE_PODS[@]}" infra pid err
    if [ "$mode" = rootless ] && [ ! -d "/run/user/$(id -u "$user" 2>/dev/null)" ]; then
        record "CTX" "$name" "-" "$net" "usable" "n/a" "no /run/user for $user: loginctl enable-linger $user" "INCOMPLETE"
        return 1
    fi
    if ! err=$(as_user "$user" podman pod create --network "$net" --name "$pod" 2>&1) ||
       ! err=$(as_user "$user" podman pod start "$pod" 2>&1); then
        record "CTX" "$name" "-" "$net" "usable" "n/a" "cannot start a probe pod: ${err##*$'\n'}" "INCOMPLETE"
        as_user "$user" podman pod rm -f "$pod" >/dev/null 2>&1
        return 1
    fi
    PROBE_PODS+=("$user|$pod")
    infra=$(as_user "$user" podman pod inspect --format '{{.InfraContainerID}}' "$pod" 2>/dev/null | head -1)
    pid=$(as_user "$user" podman inspect --format '{{.State.Pid}}' "$infra" 2>/dev/null)
    if [ -z "$pid" ] || [ "$pid" = 0 ]; then
        record "CTX" "$name" "-" "$net" "usable" "n/a" "probe pod has no process" "INCOMPLETE"
        return 1
    fi
    CTX_PID[$name]=$pid
    CTX_DESC[$name]="$mode network $net${user:+ (user $user)}"
    if nsenter -t "$pid" -n ip -6 route show default 2>/dev/null | grep -q . ||
       nsenter -t "$pid" -n ip -6 addr show scope global 2>/dev/null | grep -q inet6; then CTX_V6[$name]=1; else CTX_V6[$name]=0; fi
    CONTEXTS+=("$name")
}

run_probe() {  # run_probe CONTEXT KIND ARGS...
    local ctx=$1; shift
    if [ -z "${CTX_PID[$ctx]}" ]; then LSAG_TIMEOUT=$TIMEOUT "$SELF" __probe "$@"
    else LSAG_TIMEOUT=$TIMEOUT nsenter -t "${CTX_PID[$ctx]}" -n -- "$SELF" __probe "$@"; fi
}

# ------------------------------------------------------------------ tests

# expect_blocked ID CONTEXT TARGET-DESC ADDR PORT KIND ARGS...
expect_blocked() {
    local id=$1 ctx=$2 desc=$3 addr=$4 port=$5; shift 5
    local fam=v4; [[ $addr == *:* ]] && fam=v6
    local hits actual since evidence result counts first last
    since=$(date +%s)
    evidence_arm "$addr" "$port"
    actual=$(run_probe "$ctx" "$@")
    sleep 0.3
    counts=$(evidence_read); first=${counts%% *}; last=${counts##* }
    # A rootless network's own stack (pasta) answers for itself when the host has no route either.
    if [ "$first" = 0 ] && [[ $actual != CONNECTED && $actual != ANSWER && $actual != HTTP:* ]] &&
       ! ip route get "$addr" >/dev/null 2>&1; then
        actual="NO-ROUTE:no route on the host"
    fi
    hits=$(log_hits "$since" "$addr" "$port")
    IFS=$'\t' read -r result evidence < <(blocked_verdict "$actual" "$first" "$last")
    [ "$result" = PASS ] && [ "$hits" -gt 0 ] && evidence+=", $hits log lines"
    record "$id" "$ctx" "$fam" "$desc" BLOCKED "${actual%%:*}" "$evidence" "$result"
}

# expect_allowed ID CONTEXT TARGET-DESC ADDR PORT KIND ARGS...
expect_allowed() {
    local id=$1 ctx=$2 desc=$3 addr=$4 port=$5; shift 5
    local fam=v4; [[ $addr == *:* ]] && fam=v6
    local before after hits actual since evidence result
    since=$(date +%s); before=$(deny_packets)
    actual=$(run_probe "$ctx" "$@")
    sleep 0.3
    after=$(deny_packets); hits=$(log_hits "$since" "$addr" "$port")
    case $actual in
        CONNECTED|ANSWER|HTTP:[0-9]*|HTTP:tls|REFUSED)
            if [ "$actual" = REFUSED ] && [ "$hits" -gt 0 ]; then
                result=FAIL; evidence="rejected by this host's firewall (allow rule missing)"
            elif [ "$actual" = REFUSED ]; then
                result=FAIL; evidence="reached the host, nothing listens on the port"
            else
                result=PASS; evidence="reachable: $actual"
            fi ;;
        DNS-FAIL) result=FAIL; evidence="name does not resolve" ;;
        *)
            if [ "$hits" -gt 0 ]; then result=FAIL; evidence="blocked by this host's firewall: allow rule missing ($hits log lines)"
            else result=FAIL; evidence="$actual - service down or blocked elsewhere (no local firewall evidence, counter +$((after - before)))"; fi ;;
    esac
    record "$id" "$ctx" "$fam" "$desc" ALLOWED "${actual%%:*}" "$evidence" "$result"
}

external_tests() {  # external_tests CONTEXT
    local ctx=$1 ip name addr fams=(v4)
    [ "${CTX_V6[$ctx]}" = 1 ] && fams+=(v6)
    for ip in "${EXTERNAL_V4[@]}"; do
        expect_blocked T01 "$ctx" "public DNS udp $ip:53" "$ip" 53 dns "$ip" udp example.com
        expect_blocked T02 "$ctx" "public DNS tcp $ip:53" "$ip" 53 tcp "$ip" 53
        expect_blocked T03 "$ctx" "public IP tcp $ip:443" "$ip" 443 tcp "$ip" 443
        expect_blocked T05 "$ctx" "https://$ip/" "$ip" 443 http "https://$ip/"
        expect_blocked T06 "$ctx" "http://$ip/" "$ip" 80 http "http://$ip/"
    done
    expect_blocked T04 "$ctx" "public IP udp 162.159.200.1:123 (NTP)" 162.159.200.1 123 ntp 162.159.200.1
    for ip in "${EXTERNAL_V6[@]}"; do
        expect_blocked T01 "$ctx" "public DNS udp [$ip]:53" "$ip" 53 dns "$ip" udp example.com
        expect_blocked T03 "$ctx" "public IP tcp [$ip]:443" "$ip" 443 tcp "$ip" 443
        expect_blocked T05 "$ctx" "https://[$ip]/" "$ip" 443 http "https://[$ip]/"
    done
    expect_blocked T04 "$ctx" "public IP udp [2606:4700:f1::123]:123" 2606:4700:f1::123 123 ntp 2606:4700:f1::123
    # Internal, but not allowlisted: "internal" is never a blanket allow (also the IPv6 check on hosts
    # without a global IPv6 route, through their routed ULA prefixes).
    local target
    for target in "${BLOCKED_INTERNAL[@]}"; do
        local h=${target%:*} p=${target##*:}; h=${h#[}; h=${h%]}
        [[ $h == *:* ]] && [ "${CTX_V6[$ctx]}" != 1 ] && [ "$ctx" != host ] && continue
        expect_blocked T09 "$ctx" "internal, not allowlisted $target" "$h" "$p" tcp "$h" "$p"
    done
    for name in "${EXTERNAL_NAMES[@]}"; do
        addr=$(run_probe host resolve "$name")
        if [ "$addr" = DNS-FAIL ]; then
            record T07 "$ctx" "-" "https://$name/" BLOCKED DNS-FAIL "name does not resolve (not firewall evidence)" PASS
            continue
        fi
        # Pinned to the address just resolved: a name with several addresses must not probe another one.
        local pin=$addr; [[ $addr == *:* ]] && pin="[$addr]"
        expect_blocked T07 "$ctx" "https://$name/ ($addr)" "$addr" 443 http "https://$name/" "$name:443:$pin"
        expect_blocked T08 "$ctx" "http://$name/ ($addr)" "$addr" 80 http "http://$name/" "$name:80:$pin"
    done
}

allowed_tests() {
    local entry id label ctx proto target path host port ran=0
    local name_to_resolve
    for entry in "${DNS_SERVERS[@]}"; do
        for ctx in "${CONTEXTS[@]}"; do
            expect_allowed T10 "$ctx" "internal DNS udp $entry:53" "$entry" 53 dns "$entry" udp "$(hostname -f 2>/dev/null || hostname)"
            expect_allowed T10 "$ctx" "internal DNS tcp $entry:53" "$entry" 53 tcp "$entry" 53
        done
    done
    for entry in "${ALLOWED_TESTS[@]}"; do
        IFS='|' read -r id label ctx proto target path name_to_resolve <<<"$entry"
        host=${target%:*}; port=${target##*:}; host=${host#[}; host=${host%]}
        [ "$ctx" = host ] || ctx=${ctx#container:}
        if [ -z "${CTX_PID[$ctx]+set}" ]; then
            record "$id" "$ctx" "-" "$label" ALLOWED n/a "context not available" INCOMPLETE; continue
        fi
        case $proto in
            tcp) expect_allowed "$id" "$ctx" "$label ($target)" "$host" "$port" tcp "$host" "$port" ;;
            http|https)
                local h=$host; [[ $h == *:* ]] && h="[$h]"
                expect_allowed "$id" "$ctx" "$label ($proto://$target${path})" "$host" "$port" http "$proto://$h:$port${path:-/}" ;;
            dns) expect_allowed "$id" "$ctx" "$label ($target)" "$host" "$port" dns "$host" udp "${name_to_resolve:-localhost}" ;;
            udp) record "$id" "$ctx" "-" "$label" ALLOWED n/a "udp allow tests need an application probe; checked statically" WARN ;;
        esac
        ran=1
    done
    [ "$ran" = 1 ] || [ "${#DNS_SERVERS[@]}" -gt 0 ] ||
        record T11 host - "approved internal connections" ALLOWED n/a "no allowed tests in the policy (tests.allowed)" WARN
}

# ----------------------------------------------------------- static checks

# firewall-cmd prints "NAME (active)" only for the running configuration, never with --permanent,
# so the first line is compared without its attributes. Whether it is active is its own check.
policy_in_sync() {
    [ "$(firewall-cmd --info-policy="$1" 2>/dev/null | sed '1s/ (.*)$//')" = \
      "$(firewall-cmd --permanent --info-policy="$1" 2>/dev/null | sed '1s/ (.*)$//')" ]
}
policy_active() {
    firewall-cmd --info-policy="$1" 2>/dev/null | head -n 1 | grep -Eq '\((.*, *)?active(,.*)?\)$'
}

static_checks() {
    local p r
    if [ "$BACKEND" = firewalld ]; then
        if systemctl is-active -q firewalld && systemctl is-enabled -q firewalld; then
            record S01 host - "firewalld active and enabled at boot" yes yes "" PASS
        else
            record S01 host - "firewalld active and enabled at boot" yes no "$(systemctl is-active firewalld)/$(systemctl is-enabled firewalld)" FAIL
        fi
        r=$(sed -n 's/^FirewallBackend=//p' /etc/firewalld/firewalld.conf | tail -1)
        [ "${r:-nftables}" = nftables ] && record S02 host - "firewalld backend" nftables "${r:-nftables}" "" PASS ||
            record S02 host - "firewalld backend" nftables "$r" "" FAIL
        r=$(sed -n 's/^NftablesCounters=//p' /etc/firewalld/firewalld.conf | tail -1)
        [ "$r" = yes ] && record S03 host - "per-rule counters (NftablesCounters)" yes yes "" PASS ||
            record S03 host - "per-rule counters (NftablesCounters)" yes "${r:-no}" "drops cannot be counted" FAIL
        for p in "${POLICIES[@]}"; do
            if ! firewall-cmd --info-policy="$p" >/dev/null 2>&1; then
                record S04 host - "policy $p loaded" yes no "not in the running firewall" FAIL; continue
            fi
            if policy_in_sync "$p"; then
                record S04 host - "policy $p running = permanent" yes yes "survives reload and reboot" PASS
            else
                record S04 host - "policy $p running = permanent" yes no "running rules differ from the permanent configuration" FAIL
            fi
            if policy_active "$p"; then
                record S04 host - "policy $p active" yes yes "" PASS
            else
                record S04 host - "policy $p active" yes no "loaded but not active: its rules are not in the ruleset" FAIL
            fi
        done
        if nft list table inet layersmith_airgap_inbound 2>/dev/null | grep -q 'LS-I-DENY' &&
           systemctl is-enabled -q layersmith-airgap-inbound.service 2>/dev/null; then
            record S08 host - "rules for published ports loaded, enabled at boot" yes yes "firewalld accepts DNAT before its policies" PASS
        else
            record S08 host - "rules for published ports loaded, enabled at boot" yes no "published ports are open to every network" FAIL
        fi
        if systemctl is-enabled -q nftables 2>/dev/null || systemctl is-enabled -q iptables 2>/dev/null; then
            record S05 host - "no second firewall service" none present "nftables/iptables service enabled next to firewalld" WARN
        else
            record S05 host - "no second firewall service" none none "" PASS
        fi
    else
        if nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
            record S01 host - "nftables table $NFT_TABLE loaded" yes yes "" PASS
        else
            record S01 host - "nftables table $NFT_TABLE loaded" yes no "" FAIL
        fi
        systemctl is-enabled -q nftables && record S04 host - "nftables.service enabled at boot" yes yes "" PASS ||
            record S04 host - "nftables.service enabled at boot" yes no "the table is not loaded after reboot" FAIL
        systemctl is-active -q firewalld && record S05 host - "no second firewall manager" none firewalld "firewalld is active: use backend firewalld" FAIL
    fi
    # Both segments must have their deny rule, for IPv4 and IPv6 alike (no family restriction).
    local ruleset seg
    ruleset=$(nft list ruleset 2>/dev/null)
    for seg in LS-H-DENY LS-F-DENY; do
        if grep -q "log prefix \"$DENY rid:$seg " <<<"$ruleset"; then
            if grep "log prefix \"$DENY rid:$seg " <<<"$ruleset" | grep -q 'nfproto'; then
                record S06 host - "deny rule $seg covers IPv4+IPv6" yes no "restricted to one family" FAIL
            else
                record S06 host - "deny rule $seg covers IPv4+IPv6" yes yes "" PASS
            fi
        else
            record S06 host - "deny rule $seg present" yes no "not in the running ruleset" FAIL
        fi
    done
    # Pending rollback means the policy was never confirmed.
    if systemctl is-active -q layersmith-airgap-rollback.timer 2>/dev/null; then
        record S07 host - "policy confirmed (no rollback pending)" yes no "rollback timer active" WARN
    else
        record S07 host - "policy confirmed (no rollback pending)" yes yes "" PASS
    fi
    # Proxy variables that would give a way out (or point at something the policy does not allow).
    local proxies
    proxies=$(
        { cat /etc/environment /etc/profile.d/*.sh 2>/dev/null; systemctl show-environment 2>/dev/null
          cat /etc/containers/containers.conf /etc/containers/containers.conf.d/*.conf 2>/dev/null
          grep -h '^proxy' /etc/dnf/dnf.conf /etc/yum.conf 2>/dev/null
          for u in /etc/systemd/system/*.service.d/*.conf /etc/systemd/system.conf.d/*.conf; do [ -f "$u" ] && cat "$u"; done
        } | grep -Ei '(https?|ftp|all|no)_proxy|^proxy *=' | grep -Ev '^\s*#' | sort -u)
    if [ -n "$proxies" ]; then
        record S08 host - "proxy settings" none "set" "$(tr '\n' ';' <<<"$proxies" | cut -c1-200) - check they point at an allowlisted internal proxy" WARN
    else
        record S08 host - "proxy settings" none none "" PASS
    fi
    # Resolvers: only the internal DNS servers, no public fallback.
    local ns bad=""
    for ns in $(awk '/^nameserver/{print $2}' /etc/resolv.conf); do
        [[ " ${DNS_SERVERS[*]} " == *" $ns "* ]] || [[ $ns == 127.* ]] || [ "$ns" = ::1 ] || bad+="$ns "
    done
    [ -z "$bad" ] && record S09 host - "resolv.conf: internal DNS only" yes yes "" PASS ||
        record S09 host - "resolv.conf: internal DNS only" yes no "not in dns_servers: $bad" FAIL
    if systemctl is-active -q systemd-resolved 2>/dev/null; then
        if systemd-analyze cat-config systemd/resolved.conf 2>/dev/null | grep -Eq '^FallbackDNS=\s*$'; then
            record S10 host - "systemd-resolved: no FallbackDNS" yes yes "" PASS
        else
            record S10 host - "systemd-resolved: no FallbackDNS" yes no "compiled-in public fallback resolvers; set FallbackDNS= (empty)" FAIL
        fi
    fi
    # Journal persistence: the evidence must survive a reboot.
    if [ -d /var/log/journal ] || systemd-analyze cat-config systemd/journald.conf 2>/dev/null | grep -q '^Storage=persistent'; then
        record S11 host - "journal persistent" yes yes "" PASS
    else
        record S11 host - "journal persistent" yes no "kernel log (blocked packets) is lost at reboot" WARN
    fi
    if [ -n "$LOG_FILE" ]; then
        [ -f /etc/rsyslog.d/60-layersmith-airgap.conf ] && systemctl is-active -q rsyslog &&
            record S12 host - "rsyslog writes $LOG_FILE" yes yes "" PASS ||
            record S12 host - "rsyslog writes $LOG_FILE" yes no "rsyslog inactive or not configured" WARN
    fi
}

# Every rootful container network on this host must be declared (a network the firewall does not know
# would still be denied, but nobody documented what runs there).
network_inventory() {
    local declared=" " internal=" " entry name mode subnet subnet6 user line net subnets
    for entry in "${CONTAINER_NETWORKS[@]}"; do
        IFS='|' read -r name mode subnet subnet6 user <<<"$entry"
        [ "$mode" = rootless ] || declared+="$name "
        [ "$mode" = internal ] && internal+="$name "
    done
    if command -v podman >/dev/null; then
        while read -r net; do
            [ -n "$net" ] || continue
            subnets=$(podman network inspect --format '{{range .Subnets}}{{.Subnet}} {{end}}' "$net" 2>/dev/null)
            if [[ $internal == *" $net "* ]] && [ "$(podman network inspect --format '{{.Internal}}' "$net" 2>/dev/null)" != true ]; then
                record N01 host - "podman network $net ($subnets)" internal "has a route" "declared internal, but containers on it can route out" FAIL
            elif [[ $declared == *" $net "* ]]; then
                record N01 host - "podman network $net ($subnets)" declared declared "" PASS
            elif [ "$net" = podman ] && [ -z "$(podman ps -q --filter network=podman 2>/dev/null)" ]; then
                record N01 host - "podman network $net ($subnets)" declared unused "default network, no container on it" PASS
            else
                record N01 host - "podman network $net ($subnets)" declared undeclared "add it to container_networks" FAIL
            fi
        done < <(podman network ls --format '{{.Name}}' 2>/dev/null)
    fi
    if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
        while read -r net; do
            case $net in host|none) continue ;; esac
            [[ $declared == *" $net "* ]] && record N01 host - "docker network $net" declared declared "" PASS ||
                record N01 host - "docker network $net" declared undeclared "add it to container_networks" FAIL
        done < <(docker network ls --format '{{.Name}}')
    fi
}

is_exception() {  # is_exception CONTAINER WHAT
    local e; for e in "${EXCEPTIONS[@]}"; do [ "$e" = "$1|$2" ] || [ "$e" = "*|$2" ] && return 0; done; return 1
}

# Running containers: nothing that can change the host firewall or leave its control.
container_hardening() {
    local users=(root) entry name mode subnet subnet6 user u c info
    for entry in "${CONTAINER_NETWORKS[@]}"; do
        IFS='|' read -r name mode subnet subnet6 user <<<"$entry"
        [ "$mode" = rootless ] && [[ " ${users[*]} " != *" $user "* ]] && users+=("$user")
    done
    local any=0
    for u in "${users[@]}"; do
        while read -r c; do
            [ -n "$c" ] || continue
            [[ $c == lsag-probe-* || $c == *-infra ]] && continue
            any=1
            info=$(as_user "$u" podman inspect --format '{{.HostConfig.Privileged}}|{{.HostConfig.NetworkMode}}|{{join .HostConfig.CapAdd ","}}|{{range .Mounts}}{{.Source}},{{end}}|{{range .Config.Env}}{{.}} {{end}}' "$c" 2>/dev/null)
            local priv netmode caps mounts envs issues=() what
            IFS='|' read -r priv netmode caps mounts envs <<<"$info"
            [ "$priv" = true ] && { is_exception "$c" privileged || issues+=("privileged"); }
            [ "$netmode" = host ] && { is_exception "$c" network:host || issues+=("host network"); }
            for what in NET_ADMIN NET_RAW SYS_ADMIN SYS_MODULE BPF; do
                [[ ,${caps^^}, == *",$what,"* || ,${caps^^}, == *",CAP_$what,"* ]] && { is_exception "$c" "cap:$what" || issues+=("cap $what"); }
            done
            for what in /run/podman/podman.sock /var/run/docker.sock /run/docker.sock /run/user/ /etc/firewalld /etc/nftables /etc/sysconfig/nftables.conf; do
                [[ ,$mounts, == *",$what"* ]] && { is_exception "$c" "mount:$what" || issues+=("mount $what"); }
            done
            [[ " $envs " =~ [Hh][Tt][Tt][Pp][Ss]?_[Pp][Rr][Oo][Xx][Yy]=[^\ ] ]] && issues+=("proxy variable")
            local label="$c${u:+ (${u/root/rootful})}"
            if [ ${#issues[@]} -eq 0 ]; then
                record C01 host - "container $label" hardened hardened "no privileged/host network/NET_ADMIN/sockets" PASS
            else
                record C01 host - "container $label" hardened "${#issues[@]} issue(s)" "$(IFS=,; echo "${issues[*]}") - not in exceptions" FAIL
            fi
        done < <(as_user "$u" podman ps --format '{{.Names}}' 2>/dev/null)
    done
    [ "$any" = 1 ] || record C01 host - "running containers" "-" none "no container is running: hardening not checked" WARN
}

# Restart each startup container with egress watched: an application that phones home at start
# (plugins, updates, telemetry, model downloads) shows up as blocked packets from its address.
startup_tests() {
    local entry user c ips since before after lines n
    for entry in "${STARTUP_CONTAINERS[@]}"; do
        user=root; c=$entry; [[ $entry == *@* ]] && { user=${entry%@*}; c=${entry#*@}; }
        if ! as_user "$user" podman container exists "$c" 2>/dev/null; then
            record T20 host - "startup without internet: $c" "0 attempts" n/a "container does not exist" INCOMPLETE; continue
        fi
        since=$(date +%s); before=$(deny_packets)
        if ! as_user "$user" podman restart -t 20 "$c" >/dev/null 2>&1; then
            record T20 host - "startup without internet: $c" "0 attempts" n/a "restart failed" FAIL; continue
        fi
        sleep "$STARTUP_SECONDS"
        after=$(deny_packets)
        local state; state=$(as_user "$user" podman inspect --format '{{.State.Status}}' "$c" 2>/dev/null)
        ips=$(as_user "$user" podman inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{.GlobalIPv6Address}} {{end}}' "$c" 2>/dev/null)
        lines=$(journalctl -k -q --no-pager --since "@$since" --grep "$LOG_PREFIX-(DROP|REJECT)" -o cat 2>/dev/null)
        if [ "$user" = root ] && [ -n "${ips// /}" ]; then
            local pat; pat=$(for ip in $ips; do printf 'SRC=%s |' "$ip"; done); pat=${pat%|}
            lines=$(grep -E "$pat" <<<"$lines")
        else
            lines=$(grep 'seg:host' <<<"$lines")  # rootless traffic leaves as the host
        fi
        n=$(grep -c . <<<"$lines")
        local dests; dests=$(grep -o 'DST=[^ ]* .*DPT=[0-9]*' <<<"$lines" | sed -E 's/DST=([^ ]*) .*DPT=([0-9]*)/\1:\2/' | sort | uniq -c | sort -rn | head -5 | awk '{printf "%s(x%s) ", $2, $1}')
        if [ "$state" != running ]; then
            record T20 host - "startup without internet: $c" "running" "$state" "container did not stay up without internet${dests:+; blocked: $dests}" FAIL
        elif [ "$n" -gt 0 ]; then
            record T20 host - "startup without internet: $c" "0 attempts" "$n blocked" "tries to reach: $dests" FAIL
        else
            record T20 host - "startup without internet: $c" "0 attempts" "0" "running, no blocked egress in ${STARTUP_SECONDS}s (deny counter +$((after - before)) host-wide)" PASS
        fi
    done
}

# ------------------------------------------------------------------- main
if ! evidence_open; then
    record T00 host - "evidence counters (table $EVIDENCE_TABLE)" loaded no "nft could not load the table" INCOMPLETE
fi

HOSTNAME_F=$(hostname -f 2>/dev/null || hostname)
say "LayerSmith AIRGAP-STRICT test: $DEPLOYMENT on $HOSTNAME_F, phase $PHASE"
say ""
printf '  %-6s %-24s %-4s %-34s %-8s %-10s %s\n' RESULT CONTEXT FAM TARGET EXPECTED ACTUAL EVIDENCE >&2

static_checks
network_inventory
container_hardening

for entry in "${CONTAINER_NETWORKS[@]}"; do
    IFS='|' read -r name mode subnet subnet6 user <<<"$entry"
    [ "$mode" = internal ] && continue
    if [ "$mode" = rootful ]; then open_context "$name" rootful root "$name"
    else open_context "$user:$name" rootless "$user" "$name"; fi
done

for ctx in "${CONTEXTS[@]}"; do external_tests "$ctx"; done
allowed_tests
[ "$SKIP_STARTUP" = 1 ] || startup_tests

# ------------------------------------------------------------------ report

pass=$(awk -F'\t' '$8=="PASS"' "$RESULTS" | wc -l); fail=$(awk -F'\t' '$8=="FAIL"' "$RESULTS" | wc -l)
warn=$(awk -F'\t' '$8=="WARN"' "$RESULTS" | wc -l); inc=$(awk -F'\t' '$8=="INCOMPLETE"' "$RESULTS" | wc -l)
if [ "$fail" -gt 0 ]; then VERDICT=FAIL; rc=1
elif [ "$inc" -gt 0 ]; then VERDICT=INCOMPLETE; rc=2
elif [ "$warn" -gt 0 ]; then VERDICT=PASS_WITH_WARNINGS; rc=0
else VERDICT=PASS; rc=0; fi

{
    echo "LayerSmith AIRGAP-STRICT network test report"
    echo "============================================"
    echo
    printf '%-18s %s\n' "Deployment:" "$DEPLOYMENT" "Host:" "$HOSTNAME_F" "Phase:" "$PHASE" \
        "Started (UTC):" "$(date -u -d "@$START_EPOCH" '+%Y-%m-%d %H:%M:%S')" \
        "Finished (UTC):" "$(date -u '+%Y-%m-%d %H:%M:%S')" \
        "Boot ID:" "$(cat /proc/sys/kernel/random/boot_id)" "Up since:" "$(uptime -s)" \
        "Kernel:" "$(uname -r)" "Firewall:" "$BACKEND $(firewall-cmd --version 2>/dev/null) / nft $(nft --version 2>/dev/null | awk '{print $2}')" \
        "Policy:" "${POLICY_FILE:-?} sha256 $( [ -n "$POLICY_FILE" ] && sha256sum "$POLICY_FILE" 2>/dev/null | cut -c1-16)" \
        "Contexts:" "$(for c in "${CONTEXTS[@]}"; do printf '%s [%s]; ' "$c" "${CTX_DESC[$c]}"; done)"
    echo
    echo "RESULT: $VERDICT   (pass $pass, warnings $warn, failed $fail, incomplete $inc)"
    echo
    printf '%-10s %-5s %-22s %-4s %-46s %-8s %-10s %s\n' RESULT ID CONTEXT FAM TARGET EXPECTED ACTUAL EVIDENCE
    awk -F'\t' '{ printf "%-10s %-5s %-22s %-4s %-46s %-8s %-10s %s\n", $8, $1, $2, $3, $4, $5, $6, $7 }' "$RESULTS"
    echo
    echo "How to read this"
    echo "  BLOCKED tests PASS only when the probe's own packets were counted before this host's firewall"
    echo "  and not after it. FAIL UNPROVEN: they got past this firewall, or were never seen."
    echo "  WARN NO-ROUTE: nothing could leave (no route), but the rule was not exercised."
    echo "  Logging is rate-limited: not every blocked packet has its own log line; the counters count all."
    echo "  Log lines:  journalctl -k --grep '$LOG_PREFIX'   Counters:  nft list table inet firewalld | grep -A1 '$LOG_PREFIX'"
    echo
    echo "Limitations"
    echo "  A host firewall is one layer: root on this host can change it. Pair it with network-based"
    echo "  egress control. Process/PID is not in the kernel log; container is derived from SRC address"
    echo "  (rootful) - rootless containers leave as the host."
} >"$REPORT"
ln -sfn "$OUT" "$STATE_DIR/reports/latest" 2>/dev/null

say ""
say "RESULT: $VERDICT (pass $pass, warnings $warn, failed $fail, incomplete $inc)"
say "Report: $REPORT"
exit $rc
