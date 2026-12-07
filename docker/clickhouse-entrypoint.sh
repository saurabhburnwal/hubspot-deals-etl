#!/bin/bash
set -euo pipefail

CH_USER="${CLICKHOUSE_USER:-default}"
CH_PASSWORD="${CLICKHOUSE_PASSWORD:-}"

cat > /etc/clickhouse-server/users.d/custom.xml <<EOF
<clickhouse>
  <users>
    <${CH_USER}>
      <password replace="1">${CH_PASSWORD}</password>
      <access_management>1</access_management>
      <networks replace="1">
        <ip>::/0</ip>
      </networks>
      <profile>default</profile>
      <quota>default</quota>
    </${CH_USER}>
  </users>
</clickhouse>
EOF

chown -R clickhouse:clickhouse /var/lib/clickhouse /var/log/clickhouse-server /etc/clickhouse-server/users.d
exec su -s /bin/bash clickhouse -c "clickhouse-server --config-file=/etc/clickhouse-server/config.xml"
