#!/bin/sh
# Combined Python coverage of the addon for SonarQube: native Odoo 16 tests
# plus the Pytest domain suite, measured in the isolated test stack
# (odoo-test + postgres-test). Writes tests/coverage.xml with repository paths;
# move it to the repository root before running the scanner:
#
#   MSYS_NO_PATHCONV=1 docker compose --profile test run --rm -T odoo-test sh -s < scripts/run_coverage.sh
#   mv tests/coverage.xml coverage.xml
set -e
cd /mnt/extra-addons
OPTS="--source=uta_transport_monitor --omit=uta_transport_monitor/tests/*,uta_transport_monitor/__manifest__.py"
DB="cov_$(date +%s)"

python3 -m coverage erase
python3 -m coverage run $OPTS "$(which odoo)" -c /etc/odoo/odoo.conf \
    --db_host="$HOST" --db_port="$PORT" --db_user="$USER" --db_password="$PASSWORD" \
    -d "$DB" -i uta_transport_monitor --test-enable --test-tags /uta_transport_monitor \
    --stop-after-init --http-port 8072 > /tmp/odoo-tests.log 2>&1
grep -E "tests when loading" /tmp/odoo-tests.log | tail -1
if grep -qE "FAIL:|ERROR: .*Test" /tmp/odoo-tests.log; then
    echo "Native Odoo tests failed; see /tmp/odoo-tests.log" >&2
    exit 1
fi

python3 -m coverage run -a $OPTS -m pytest -c /workspace/pytest.ini /workspace/tests/unit -q -p no:cacheprovider | tail -1
python3 -m coverage report | tail -1
python3 -m coverage xml -o /tmp/coverage.xml > /dev/null
sed "s#<source>/mnt/extra-addons#<source>addons#g" /tmp/coverage.xml > /workspace/tests/coverage.xml
