#!/bin/sh
set -e

suffix=".dev.conf"
[ "$DOJO_ENV" = "production" ] && suffix=".prod.conf"

for f in /etc/nginx/conf.d/*"$suffix"; do
    ln -sf "$f" "${f%$suffix}.conf"
done

# Pick the certificate for each HTTPS server: one provided in /etc/nginx/tls
# (data/tls on the host) if present, otherwise Let's Encrypt via ACME.
# Lookup order: tls/<hostname>/{fullchain,privkey}.pem, then tls/{fullchain,privkey}.pem.
tls_conf() {
    role="$1"
    host="$2"
    out="/etc/nginx/conf.d/tls-${role}.conf"
    for dir in "/etc/nginx/tls/${host}" /etc/nginx/tls; do
        if [ -f "${dir}/fullchain.pem" ] && [ -f "${dir}/privkey.pem" ]; then
            echo "dojo: ${host}: using provided certificate ${dir}/fullchain.pem"
            printf "ssl_certificate     %s/fullchain.pem;\nssl_certificate_key %s/privkey.pem;\n" "$dir" "$dir" > "$out"
            return
        fi
    done
    echo "dojo: ${host}: no provided certificate, using Let's Encrypt"
    cat > "$out" <<'EOF'
acme_certificate      letsencrypt;
ssl_certificate       $acme_certificate;
ssl_certificate_key   $acme_certificate_key;
ssl_certificate_cache max=2;
EOF
}

if [ "$DOJO_ENV" = "production" ]; then
    tls_conf dojo "$DOJO_HOST"
    tls_conf future "future.$DOJO_HOST"
    tls_conf workspace "$WORKSPACE_HOST"
fi
