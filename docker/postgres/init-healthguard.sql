\getenv app_password HEALTHGUARD_DB_PASSWORD
CREATE ROLE eldercare_app WITH LOGIN PASSWORD :'app_password';
GRANT CONNECT ON DATABASE eldercare_dev TO eldercare_app;
GRANT USAGE, CREATE ON SCHEMA public TO eldercare_app;
