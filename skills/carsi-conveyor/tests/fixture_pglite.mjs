// PGlite fixture for the prod-lockout hold tests. Seeds the three tables resolveSessionRole reads
// plus two roles: `reader` (SELECT only) and `writer` (SELECT + INSERT on lms_users, the planted
// defect). Then serves the database over a socket AS the requested user, so psql connects with
// exactly that role's privileges. `postgres` is the superuser (the other planted defect).
// usage: node fixture_pglite.mjs <dir> <user> <port>
import { PGlite } from '@electric-sql/pglite';
import { PGLiteSocketServer } from '@electric-sql/pglite-socket';

const [dir, user, port] = process.argv.slice(2);
const seed = new PGlite(dir);
await seed.exec(`
CREATE TABLE IF NOT EXISTS lms_users (id uuid PRIMARY KEY, email text NOT NULL, is_active boolean NOT NULL, role text);
CREATE TABLE IF NOT EXISTS lms_roles (id int PRIMARY KEY, name text NOT NULL);
CREATE TABLE IF NOT EXISTS lms_user_roles (user_id uuid NOT NULL, role_id int NOT NULL);
DELETE FROM lms_user_roles; DELETE FROM lms_users; DELETE FROM lms_roles;
INSERT INTO lms_roles VALUES (1, 'admin'), (2, 'instructor'), (3, 'student');
-- admin through a role row
INSERT INTO lms_users VALUES ('00000000-0000-0000-0000-000000000001', 'phill.m@carsi.com.au', true, 'student');
INSERT INTO lms_user_roles VALUES ('00000000-0000-0000-0000-000000000001', 1);
-- admin through the column only (no role rows)
INSERT INTO lms_users VALUES ('00000000-0000-0000-0000-000000000002', 'support@carsi.com.au', true, 'admin');
-- column says admin but a student role row outranks it -> effective student
INSERT INTO lms_users VALUES ('00000000-0000-0000-0000-000000000003', 'staff.student@carsi.com.au', true, 'admin');
INSERT INTO lms_user_roles VALUES ('00000000-0000-0000-0000-000000000003', 3);
-- admin but inactive
INSERT INTO lms_users VALUES ('00000000-0000-0000-0000-000000000004', 'inactive@carsi.com.au', false, 'admin');
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reader') THEN CREATE ROLE reader LOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'writer') THEN CREATE ROLE writer LOGIN; END IF;
END $$;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON DATABASE postgres FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO reader, writer;
GRANT SELECT ON lms_users, lms_roles, lms_user_roles TO reader, writer;
GRANT INSERT ON lms_users TO writer;
`);
await seed.close();
const db = user === 'postgres' ? new PGlite(dir) : new PGlite(dir, { username: user });
await db.waitReady;
const server = new PGLiteSocketServer({ db, port: Number(port), host: '127.0.0.1' });
await server.start();
console.log('READY');
process.on('SIGTERM', async () => { await server.stop(); await db.close(); process.exit(0); });
