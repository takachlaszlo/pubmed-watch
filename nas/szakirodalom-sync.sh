#!/bin/bash
# szakirodalom.hemomir.hu tükrözése: a NAS egyirányúan felküldi a VPS-re az olvasólistát és a PDF-eket.
#
# A DSM Feladatütemezőjéből fut, root felhasználóként, naponta egyszer 10:00-kor (a 07–08 órás letöltés és a
# 08:30-as értékelés után, hogy a napi új cikkek és a karanténba tettek is bekerüljenek):
#   bash /volume1/docker/pubmed-watch/szakirodalom-sync.sh
# A VPS-en a kulcs csak egyetlen mappába írhat (rrsync), mást nem futtathat; a VPS a NAS-hoz nem fér hozzá.
# Amit a NAS-on törölnek vagy karanténba tesznek, az a VPS-ről is eltűnik; a VPS-en tett változás nem jön vissza.
#
# Bemenet: a pubmed-watch által félóránként frissített data/web-export mappa (library.json, library.json.gz,
# pdfs.tsv). A PDF-eket egy helyi mappába `<pmid>.pdf` néven hardlinkeli (helyet nem foglal), és azt tükrözi.
set -u

VPS="${SZAKIRODALOM_VPS:-szakirodalom-sync@100.107.99.76}"   # hemomir-leaseweb a Tailscale-hálón
PDF_ROOT=/volume1/docker/n8n/shared/pubmed-pdf
BASE=/volume1/docker/pubmed-watch
EXPORT="$BASE/data/web-export"
STAGE="$BASE/web-sync"                 # <pmid>.pdf hardlinkek (ugyanazon a köteten, ezért nem foglalnak helyet)
LOG="$BASE/data/szakirodalom-sync.log"
KEY=/root/.ssh/szakirodalom_sync       # a privát kulcs a megosztott mappákon kívül marad
PUB="$BASE/szakirodalom-sync-kulcs.pub"
KNOWN=/root/.ssh/szakirodalom_known_hosts

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

# egyszerre csak egy példány
LOCK="$STAGE.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
    if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +180 2>/dev/null)" ]; then rmdir "$LOCK"; mkdir "$LOCK" || exit 0
    else exit 0; fi
fi
trap 'rmdir "$LOCK"' EXIT

# a napló legyen rövid
if [ -f "$LOG" ] && [ "$(wc -l < "$LOG")" -gt 2000 ]; then tail -n 1000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"; fi

# első futás: kulcs készül, a nyilvános fele a pubmed-watch mappába kerül (ezt kell a VPS-re felvenni)
if [ ! -f "$KEY" ]; then
    mkdir -p /root/.ssh && chmod 700 /root/.ssh
    ssh-keygen -q -t ed25519 -N '' -C "becalel-szakirodalom-sync" -f "$KEY" || { log "HIBA: kulcs nem készült"; exit 1; }
    log "új kulcs készült, nyilvános fele: $PUB"
fi
cp "$KEY.pub" "$PUB" 2>/dev/null

if [ ! -s "$EXPORT/library.json" ] || [ ! -f "$EXPORT/pdfs.tsv" ]; then
    log "nincs még web-export (a pubmed-watch félóránként írja); kihagyva"
    exit 0
fi

# a PDF-ek <pmid>.pdf néven, a lista szerint; ami kikerült a listából, kikerül innen is
NEW="$STAGE/pdf.new"
rm -rf "$NEW" && mkdir -p "$NEW" || { log "HIBA: $NEW nem hozható létre"; exit 1; }
missing=0
while IFS=$'\t' read -r pmid rel; do
    case "$pmid" in (''|*[!0-9]*) continue ;; esac
    case "$rel" in (*..*|/*) continue ;; esac
    if [ -f "$PDF_ROOT/$rel" ]; then ln "$PDF_ROOT/$rel" "$NEW/$pmid.pdf" 2>/dev/null || cp -p "$PDF_ROOT/$rel" "$NEW/$pmid.pdf"
    else missing=$((missing + 1)); fi
done < "$EXPORT/pdfs.tsv"
rm -rf "$STAGE/pdf" && mv "$NEW" "$STAGE/pdf"
count=$(find "$STAGE/pdf" -name '*.pdf' | wc -l)

SSH="ssh -i $KEY -o BatchMode=yes -o IdentitiesOnly=yes -o UserKnownHostsFile=$KNOWN -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20"
# A Synology Tailscale-csomagja alapból userspace módban fut: a NAS programjai így nem érik el közvetlenül a
# tailnet-címeket (időtúllépés). A `tailscale nc` a Tailscale saját csatornáján viszi át a kapcsolatot.
TS=$(command -v tailscale 2>/dev/null || true)
[ -z "$TS" ] && [ -x /var/packages/Tailscale/target/bin/tailscale ] && TS=/var/packages/Tailscale/target/bin/tailscale
[ -n "$TS" ] && SSH="$SSH -o ProxyCommand='$TS nc %h %p'"
OPTS="-rt --delete --delay-updates --chmod=D755,F644 --timeout=600"

# előbb a PDF-ek, utána a lista: a lista így sosem mutat olyan PDF-re, ami még nincs fent
if ! out=$(rsync $OPTS -e "$SSH" "$STAGE/pdf/" "$VPS:pdf/" 2>&1); then
    log "HIBA: PDF-ek szinkronja: $(echo "$out" | tail -n 3 | tr '\n' ' ')"; exit 1
fi
if ! out=$(rsync -t --chmod=F644 --timeout=120 -e "$SSH" "$EXPORT/library.json" "$EXPORT/library.json.gz" "$VPS:" 2>&1); then
    log "HIBA: lista szinkronja: $(echo "$out" | tail -n 3 | tr '\n' ' ')"; exit 1
fi
log "rendben: $count PDF, a listában $(grep -o '"pmid"' "$EXPORT/library.json" | wc -l) cikk$([ "$missing" -gt 0 ] && echo ", $missing PDF nem található")"
