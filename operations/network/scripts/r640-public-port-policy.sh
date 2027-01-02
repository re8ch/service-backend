#!/usr/bin/env bash
# Close r640 ports that only internal callers need on the WAN-facing interface.
#
# UFW evaluates rules in order. The RFC1918 allow rules come first, so LAN,
# private-network and cluster callers keep their access. These rules must stay
# ahead of the catch-all allow for the router's default DNAT.
# Run as root on r640. Running it again makes no change.
set -euo pipefail

iface=eno2np1
host=192.168.88.251
# First position after the RFC1918, 22/80/443 and first SIP carrier rules.
position=8

close() {
  local proto=$1 ports=$2 note=$3
  ufw insert "$position" deny in on "$iface" to "$host" port "$ports" \
    proto "$proto" comment "close public: $note"
}

close tcp 111,8080,8888,8889,12094,12095,16443,18080,18081,18091,19080,19443,19444 'internal services'
close udp 111 'rpcbind'
close tcp 2049,6080,8765,9101,9598,9631,9964,10260 'nfs and metrics'
close tcp 5060,5080,5160 'sip'
close udp 5060,5080,5160 'sip'
close tcp 5432:5438,6432 'postgres'
close tcp 3000 'supabase studio'

# Inserted last so that the carrier rules end up ahead of the SIP deny.
for carrier in 172.226.0.17 172.227.0.17; do
  ufw insert "$position" allow in on "$iface" from "$carrier" to "$host" \
    port 5060 proto udp comment 'sip carrier'
done

# The kubelet port keeps its per-node allow rules, so its deny goes right
# before the open kubelet rule instead of at the top.
open_rule=$(ufw status numbered |
  sed -nE 's/^\[ *([0-9]+)\] 10250\/tcp +ALLOW IN +Anywhere .*/\1/p' | head -n 1)
if [[ -n $open_rule ]]; then
  ufw insert "$open_rule" deny in on "$iface" to "$host" port 10250 \
    proto tcp comment 'close public: kubelet'
fi

ufw status numbered
