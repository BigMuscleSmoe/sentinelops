"""The runbooks' titles, and which one is each demo fault's own: runbooks/*.md's, which a test ties these to."""

# Each file's first line, "# Runbook: <title>".
TITLES = {
    "bad-deploy.md": "Bad deploy (a release that fails requests)",
    "db-pool-exhaustion.md": "Database connection pool exhaustion",
    "downstream-timeout.md": "payments-api timeouts (a slow downstream)",
    "lambda-throttling.md": "Lambda concurrency throttling",
    "memory-leak.md": "Memory leak",
    "slow-database.md": "Slow database queries",
    "traffic-surge.md": "Traffic surge",
}
# The runbook a diagnosis of each injected fault should cite (the page's "runbook matches").
FOR_MODE = {
    "bad_deploy": "bad-deploy.md",
    "db_pool_exhaustion": "db-pool-exhaustion.md",
    "downstream_timeout": "downstream-timeout.md",
}
