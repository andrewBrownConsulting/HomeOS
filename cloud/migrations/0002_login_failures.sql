CREATE TABLE login_failures (ip TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE INDEX login_failures_ip_ts ON login_failures (ip, ts);
