#!/bin/sh
set -eu

# The same UID must be used by the owner match and by the privilege drop.
if [ "$(id -u "${AUDIT_AGENT_USER-claude}")" != 10002 ]; then
    echo "audit-runner: the container requires agent UID 10002" >&2
    exit 1
fi

install_rules() {
    firewall=$1
    case "$firewall" in
        iptables)
            blocked='0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 198.18.0.0/15 224.0.0.0/4 240.0.0.0/4'
            ;;
        ip6tables)
            blocked='::/128 ::1/128 ::ffff:0:0/96 64:ff9b::/96 64:ff9b:1::/48 fc00::/7 fe80::/10 fec0::/10 ff00::/8'
            ;;
    esac

    if "$firewall" -w -S IMGA_AUDIT >/dev/null 2>&1; then
        "$firewall" -w -F IMGA_AUDIT || return 1
    else
        "$firewall" -w -N IMGA_AUDIT || return 1
    fi
    if [ "$firewall" = iptables ]; then
        "$firewall" -w -A IMGA_AUDIT -p tcp -d 127.0.0.1 \
            --dport "${AUDIT_PROXY_PORT:-8701}" -j ACCEPT || return 1
    fi
    resolvers=$(awk '$1 == "nameserver" {print $2}' /etc/resolv.conf) || return 1
    for resolver in $resolvers; do
        case "$firewall/$resolver" in
            iptables/*:*) continue ;;
            ip6tables/*:*) ;;
            ip6tables/*) continue ;;
        esac
        for proto in tcp udp; do
            # Docker rewrites its resolver's destination port before OUTPUT filtering.
            # Check the original DNS port so other services on that IP stay private.
            "$firewall" -w -A IMGA_AUDIT -d "$resolver" -p "$proto" \
                -m conntrack --ctorigdstport 53 -j ACCEPT || return 1
        done
    done
    # Operator-supplied extras, e.g. the host's own public addresses: traffic from the
    # bridge reaches host services that the internet-facing firewall would refuse.
    for network in $(echo "${AUDIT_FIREWALL_EXTRA_BLOCK:-}" | tr ',' ' '); do
        case "$firewall/$network" in
            iptables/*:*|ip6tables/*.*) continue ;;
        esac
        blocked="$blocked $network"
    done
    for network in $blocked; do
        "$firewall" -w -A IMGA_AUDIT -d "$network" -j REJECT || return 1
    done
    "$firewall" -w -A IMGA_AUDIT -m addrtype --dst-type LOCAL -j REJECT || return 1
    if ! "$firewall" -w -C OUTPUT -m owner --uid-owner 10002 -j IMGA_AUDIT 2>/dev/null; then
        "$firewall" -w -I OUTPUT 1 -m owner --uid-owner 10002 -j IMGA_AUDIT || return 1
    fi
}

install_firewall() {
    install_rules iptables || return 1
    if ip6tables -w -S OUTPUT >/dev/null 2>&1; then
        install_rules ip6tables || return 1
    else
        # Even a directly connected non-loopback route requires IPv6 filtering.
        routes=$(ip -6 route show table all) || return 1
        if [ -n "$(echo "$routes" | awk 'NF && $0 !~ / dev lo( |$)/ {print}')" ]; then
            echo "audit-runner: IPv6 is routed but ip6tables is unavailable" >&2
            return 1
        fi
        echo "audit-runner: ip6tables unavailable; no non-loopback IPv6 route, skipping IPv6 rules" >&2
    fi
}

if ! install_firewall; then
    if [ "${AUDIT_RUNNER_ALLOW_UNFILTERED:-0}" != 1 ]; then
        echo "audit-runner: agent firewall setup failed; refusing to start" >&2
        exit 1
    fi
    echo "audit-runner: DEVELOPMENT ONLY, starting with incomplete agent firewall" >&2
fi

cd /opt/audit-runner
exec setpriv --bounding-set=-net_admin --inh-caps=-all --ambient-caps=-all \
    --no-new-privs python -m imga_audit_runner
