-- Practice Desk schema. Run by the migration role only (never by the app).
CREATE EXTENSION IF NOT EXISTS vector;

-- ---------- identity (not tenant data) ----------
CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email text NOT NULL UNIQUE CHECK (email = lower(email)),
  name text NOT NULL,
  password_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE sessions (
  token_hash text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL
);

-- ---------- tenancy ----------
CREATE TABLE firms (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE firm_members (
  firm_id uuid NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role text NOT NULL CHECK (role IN ('owner','admin','accountant','client')),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (firm_id, user_id)
);
CREATE TABLE clients (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  firm_id uuid NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  name text NOT NULL,
  index_version bigint NOT NULL DEFAULT 0,   -- bumped when searchable content changes
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (firm_id, name),
  UNIQUE (firm_id, id)
);
CREATE TABLE client_members (
  firm_id uuid NOT NULL,
  client_id uuid NOT NULL,
  user_id uuid NOT NULL,
  PRIMARY KEY (client_id, user_id),
  FOREIGN KEY (firm_id, client_id) REFERENCES clients(firm_id, id) ON DELETE CASCADE,
  FOREIGN KEY (firm_id, user_id) REFERENCES firm_members(firm_id, user_id) ON DELETE CASCADE
);
CREATE TABLE invites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  firm_id uuid NOT NULL REFERENCES firms(id) ON DELETE CASCADE,
  client_id uuid,
  email text NOT NULL CHECK (email = lower(email)),
  role text NOT NULL CHECK (role IN ('admin','accountant','client')),
  token_hash text NOT NULL UNIQUE,
  created_by uuid NOT NULL REFERENCES users(id),
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (role <> 'client' OR client_id IS NOT NULL),
  FOREIGN KEY (firm_id, client_id) REFERENCES clients(firm_id, id) ON DELETE CASCADE
);

-- ---------- documents ----------
CREATE TABLE documents (
  id uuid PRIMARY KEY,
  firm_id uuid NOT NULL,
  client_id uuid NOT NULL,
  sha256 text NOT NULL,
  filename text NOT NULL,
  mime text NOT NULL CHECK (mime IN ('application/pdf','image/png','image/jpeg')),
  size_bytes bigint NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','processing','ready','failed')),
  stage text NOT NULL DEFAULT 'extraction' CHECK (stage IN ('extraction','ocr','indexing','done')),
  error_code text,
  error_message text,
  page_count int,
  doc_type text,
  title text,
  extraction jsonb,
  active_version int NOT NULL DEFAULT 0,     -- 0 = nothing searchable yet
  uploaded_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  ready_at timestamptz,
  UNIQUE (client_id, sha256),                -- same bytes, same workspace => same document
  UNIQUE (firm_id, client_id, id),
  FOREIGN KEY (firm_id, client_id) REFERENCES clients(firm_id, id) ON DELETE CASCADE
);
CREATE TABLE jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  firm_id uuid NOT NULL,
  client_id uuid NOT NULL,
  document_id uuid NOT NULL UNIQUE,
  stage text NOT NULL DEFAULT 'extraction' CHECK (stage IN ('extraction','ocr','indexing')),
  lane text NOT NULL DEFAULT 'light' CHECK (lane IN ('light','ocr')),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
  attempts int NOT NULL DEFAULT 0,           -- attempts of the current stage
  max_attempts int NOT NULL DEFAULT 3,
  run_after timestamptz NOT NULL DEFAULT now(),
  lease_token uuid,
  lease_until timestamptz,
  started_at timestamptz,
  fault text,                                -- demo-only simulated failure
  last_error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (firm_id, client_id, document_id) REFERENCES documents(firm_id, client_id, id) ON DELETE CASCADE
);
CREATE INDEX jobs_claim ON jobs (lane, status, run_after);
CREATE TABLE job_events (
  id bigserial PRIMARY KEY,
  firm_id uuid NOT NULL, client_id uuid NOT NULL, document_id uuid NOT NULL,
  at timestamptz NOT NULL DEFAULT now(),
  stage text NOT NULL, attempt int NOT NULL, event text NOT NULL, detail text,
  FOREIGN KEY (firm_id, client_id, document_id) REFERENCES documents(firm_id, client_id, id) ON DELETE CASCADE
);
CREATE INDEX job_events_doc ON job_events (document_id, id);
CREATE TABLE pages (
  firm_id uuid NOT NULL, client_id uuid NOT NULL, document_id uuid NOT NULL,
  page int NOT NULL CHECK (page >= 1),
  method text NOT NULL,                      -- digital | ocr | mixed | blank | pending_ocr
  data jsonb NOT NULL,
  PRIMARY KEY (document_id, page),
  FOREIGN KEY (firm_id, client_id, document_id) REFERENCES documents(firm_id, client_id, id) ON DELETE CASCADE
);
CREATE TABLE chunks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  firm_id uuid NOT NULL, client_id uuid NOT NULL, document_id uuid NOT NULL,
  index_version int NOT NULL,
  ordinal int NOT NULL,
  kind text NOT NULL,                        -- clause | paragraph | row | block
  page int NOT NULL CHECK (page >= 1),
  section text NOT NULL DEFAULT '',
  heading text NOT NULL DEFAULT '',
  text text NOT NULL,
  lines jsonb NOT NULL,                      -- [{page, bbox, text}] source anchors
  method text NOT NULL,
  needs_review boolean NOT NULL DEFAULT false,
  embedding_model text,
  embedding vector(384),
  tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', heading), 'A') || setweight(to_tsvector('english', text), 'D')) STORED,
  UNIQUE (document_id, index_version, ordinal),   -- retries cannot create duplicates
  FOREIGN KEY (firm_id, client_id, document_id) REFERENCES documents(firm_id, client_id, id) ON DELETE CASCADE
);
CREATE INDEX chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX chunks_scope ON chunks (client_id, document_id, index_version);
CREATE TABLE parties (
  id bigserial PRIMARY KEY,
  firm_id uuid NOT NULL, client_id uuid NOT NULL, document_id uuid NOT NULL,
  index_version int NOT NULL,
  role text NOT NULL,                        -- seller | manufacturer | bill_to | ship_to | gst_registrant | counterparty
  name text NOT NULL, name_key text NOT NULL, alias_key text,
  name_source jsonb NOT NULL,
  gstin text, gstin_source jsonb,
  needs_review boolean NOT NULL DEFAULT false,
  FOREIGN KEY (firm_id, client_id, document_id) REFERENCES documents(firm_id, client_id, id) ON DELETE CASCADE
);
CREATE INDEX parties_scope ON parties (client_id, document_id, index_version);

-- ---------- chat ----------
CREATE TABLE chats (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  firm_id uuid NOT NULL, client_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (firm_id, client_id, id),
  FOREIGN KEY (firm_id, client_id) REFERENCES clients(firm_id, id) ON DELETE CASCADE
);
CREATE TABLE messages (
  id bigserial PRIMARY KEY,
  firm_id uuid NOT NULL, client_id uuid NOT NULL, chat_id uuid NOT NULL,
  question text NOT NULL,
  answer jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (firm_id, client_id, chat_id) REFERENCES chats(firm_id, client_id, id) ON DELETE CASCADE
);

-- ---------- request context (transaction-local settings) ----------
CREATE FUNCTION ctx_user() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;
CREATE FUNCTION ctx_firm() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.firm_id', true), '')::uuid $$;
CREATE FUNCTION ctx_client() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.client_id', true), '')::uuid $$;

-- Functions that must see across RLS are owned by a NOLOGIN role with narrow grants.
CREATE FUNCTION firm_role(p_user uuid, p_firm uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT role FROM firm_members WHERE user_id = p_user AND firm_id = p_firm $$;

CREATE FUNCTION can_access_client(p_user uuid, p_client uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM clients c JOIN firm_members m ON m.firm_id = c.firm_id AND m.user_id = p_user
    WHERE c.id = p_client AND (m.role IN ('owner','admin')
      OR EXISTS (SELECT 1 FROM client_members cm WHERE cm.client_id = c.id AND cm.user_id = p_user))) $$;

CREATE FUNCTION firm_has_no_members(p_firm uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT NOT EXISTS (SELECT 1 FROM firm_members WHERE firm_id = p_firm) $$;

-- Returns a row only when the user may open the client; firm comes from the DB, never the request.
CREATE FUNCTION resolve_client(p_user uuid, p_client uuid) RETURNS TABLE (firm_id uuid, role text, client_name text, firm_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT c.firm_id, m.role, c.name, f.name FROM clients c
  JOIN firms f ON f.id = c.firm_id
  JOIN firm_members m ON m.firm_id = c.firm_id AND m.user_id = p_user
  WHERE c.id = p_client AND can_access_client(p_user, p_client) $$;

CREATE FUNCTION peek_invite(p_hash text) RETURNS TABLE (firm_name text, client_name text, role text, email text, state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT f.name, c.name, i.role, i.email,
    CASE WHEN i.revoked_at IS NOT NULL THEN 'revoked' WHEN i.used_at IS NOT NULL THEN 'used'
         WHEN i.expires_at <= now() THEN 'expired' ELSE 'valid' END
  FROM invites i JOIN firms f ON f.id = i.firm_id LEFT JOIN clients c ON c.id = i.client_id
  WHERE i.token_hash = p_hash $$;

-- Single use is enforced by the conditional UPDATE: two concurrent accepts cannot both match.
CREATE FUNCTION accept_invite(p_hash text, p_user uuid) RETURNS TABLE (firm_id uuid, client_id uuid, role text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
#variable_conflict use_column
DECLARE inv invites%ROWTYPE; existing text;
BEGIN
  UPDATE invites i SET used_at = now()
   WHERE i.token_hash = p_hash AND i.used_at IS NULL AND i.revoked_at IS NULL AND i.expires_at > now()
     AND i.email = (SELECT u.email FROM users u WHERE u.id = p_user)
     AND (SELECT m.role FROM firm_members m WHERE m.firm_id = i.firm_id AND m.user_id = i.created_by) IN ('owner','admin')
   RETURNING * INTO inv;
  IF NOT FOUND THEN RETURN; END IF;
  INSERT INTO firm_members (firm_id, user_id, role) VALUES (inv.firm_id, p_user, inv.role)
    ON CONFLICT DO NOTHING;                      -- an invite never changes an existing role
  SELECT m.role INTO existing FROM firm_members m WHERE m.firm_id = inv.firm_id AND m.user_id = p_user;
  IF inv.client_id IS NOT NULL THEN
    INSERT INTO client_members (firm_id, client_id, user_id) VALUES (inv.firm_id, inv.client_id, p_user)
      ON CONFLICT DO NOTHING;
  END IF;
  RETURN QUERY SELECT inv.firm_id, inv.client_id, existing;
END $$;

-- Aggregate numbers only; no tenant content.
CREATE FUNCTION queue_metrics() RETURNS TABLE (lane text, queued bigint, running bigint, failed bigint, oldest_queued_seconds double precision, firms_waiting bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT lane, count(*) FILTER (WHERE status='queued'), count(*) FILTER (WHERE status='running'),
    count(*) FILTER (WHERE status='failed'),
    coalesce(extract(epoch FROM now() - min(run_after) FILTER (WHERE status='queued' AND run_after <= now())), 0)::float8,
    count(DISTINCT firm_id) FILTER (WHERE status='queued')
  FROM jobs GROUP BY lane $$;

-- ---------- roles ----------
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pd_definer') THEN CREATE ROLE pd_definer NOLOGIN BYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pd_api') THEN CREATE ROLE pd_api LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pd_worker') THEN CREATE ROLE pd_worker LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; END IF;
END $$;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pd_api, pd_worker, pd_definer;
GRANT SELECT ON firms, clients, users, firm_members, client_members, jobs TO pd_definer;
GRANT SELECT, UPDATE ON invites TO pd_definer;
GRANT INSERT ON firm_members, client_members TO pd_definer;
DO $$ DECLARE f text; BEGIN
  FOREACH f IN ARRAY ARRAY['firm_role(uuid,uuid)','can_access_client(uuid,uuid)','resolve_client(uuid,uuid)','firm_has_no_members(uuid)',
    'peek_invite(text)','accept_invite(text,uuid)','queue_metrics()'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT CREATE ON SCHEMA public TO pd_definer');
    EXECUTE format('ALTER FUNCTION %s OWNER TO pd_definer', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO pd_api', f);
  END LOOP;
  REVOKE CREATE ON SCHEMA public FROM pd_definer;
END $$;

GRANT SELECT, INSERT ON users TO pd_api;
GRANT SELECT, INSERT, DELETE ON sessions TO pd_api;
GRANT SELECT, INSERT ON firms TO pd_api;
GRANT SELECT, INSERT, DELETE ON firm_members, client_members TO pd_api;
GRANT SELECT, INSERT, UPDATE ON clients TO pd_api;
GRANT SELECT, INSERT ON invites TO pd_api;
GRANT UPDATE (revoked_at) ON invites TO pd_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, jobs TO pd_api;
GRANT SELECT, INSERT ON job_events TO pd_api;
GRANT SELECT ON pages, chunks, parties TO pd_api;
GRANT SELECT, INSERT, DELETE ON chats TO pd_api;
GRANT SELECT, INSERT ON messages TO pd_api;

GRANT SELECT, UPDATE ON jobs TO pd_worker;
GRANT SELECT, UPDATE ON documents TO pd_worker;
GRANT SELECT ON clients TO pd_worker;
GRANT UPDATE (index_version) ON clients TO pd_worker;
GRANT SELECT, INSERT ON job_events TO pd_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON pages, chunks, parties TO pd_worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO pd_api, pd_worker;

-- ---------- row-level security ----------
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['firms','firm_members','clients','client_members','invites','documents','jobs',
                           'job_events','pages','chunks','parties','chats','messages'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

CREATE POLICY api_firm_read ON firms FOR SELECT TO pd_api USING (firm_role(ctx_user(), id) IS NOT NULL);
CREATE POLICY api_firm_new ON firms FOR INSERT TO pd_api WITH CHECK (id = ctx_firm());
CREATE POLICY api_members_read ON firm_members FOR SELECT TO pd_api
  USING (user_id = ctx_user() OR (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin')));
-- Direct inserts are possible only for the creator of a brand-new firm; everyone else joins via accept_invite().
CREATE POLICY api_members_new ON firm_members FOR INSERT TO pd_api
  WITH CHECK (user_id = ctx_user() AND firm_id = ctx_firm() AND role = 'owner' AND firm_has_no_members(firm_id));
CREATE POLICY api_members_del ON firm_members FOR DELETE TO pd_api
  USING (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin') AND role <> 'owner');
CREATE POLICY api_clients_read ON clients FOR SELECT TO pd_api USING (firm_id = ctx_firm() AND can_access_client(ctx_user(), id));
CREATE POLICY api_clients_new ON clients FOR INSERT TO pd_api WITH CHECK (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin'));
CREATE POLICY api_clients_upd ON clients FOR UPDATE TO pd_api USING (firm_id = ctx_firm() AND can_access_client(ctx_user(), id));
CREATE POLICY api_cm_read ON client_members FOR SELECT TO pd_api
  USING (firm_id = ctx_firm() AND (user_id = ctx_user() OR firm_role(ctx_user(), firm_id) IN ('owner','admin')));
CREATE POLICY api_cm_new ON client_members FOR INSERT TO pd_api WITH CHECK (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin'));
CREATE POLICY api_cm_del ON client_members FOR DELETE TO pd_api USING (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin'));
CREATE POLICY api_invites ON invites FOR ALL TO pd_api
  USING (firm_id = ctx_firm() AND firm_role(ctx_user(), firm_id) IN ('owner','admin'))
  WITH CHECK (firm_id = ctx_firm() AND created_by = ctx_user() AND firm_role(ctx_user(), firm_id) IN ('owner','admin'));

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['documents','jobs','job_events','pages','chunks','parties'] LOOP
    EXECUTE format('CREATE POLICY api_client_scope ON %I FOR ALL TO pd_api
      USING (firm_id = ctx_firm() AND client_id = ctx_client() AND can_access_client(ctx_user(), client_id))
      WITH CHECK (firm_id = ctx_firm() AND client_id = ctx_client() AND can_access_client(ctx_user(), client_id))', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['documents','job_events','pages','chunks','parties'] LOOP
    EXECUTE format('CREATE POLICY worker_scope ON %I FOR ALL TO pd_worker
      USING (firm_id = ctx_firm() AND client_id = ctx_client()) WITH CHECK (firm_id = ctx_firm() AND client_id = ctx_client())', t);
  END LOOP;
END $$;
-- Chats belong to one user inside one client.
CREATE POLICY api_chats ON chats FOR ALL TO pd_api
  USING (user_id = ctx_user() AND firm_id = ctx_firm() AND client_id = ctx_client() AND can_access_client(ctx_user(), client_id))
  WITH CHECK (user_id = ctx_user() AND firm_id = ctx_firm() AND client_id = ctx_client() AND can_access_client(ctx_user(), client_id));
CREATE POLICY api_messages ON messages FOR ALL TO pd_api
  USING (firm_id = ctx_firm() AND client_id = ctx_client() AND EXISTS (SELECT 1 FROM chats c WHERE c.id = chat_id))
  WITH CHECK (firm_id = ctx_firm() AND client_id = ctx_client() AND EXISTS (SELECT 1 FROM chats c WHERE c.id = chat_id));
-- The worker sees queue metadata for all firms, but document content only for the job it is running.
CREATE POLICY worker_jobs ON jobs FOR ALL TO pd_worker USING (true) WITH CHECK (true);
CREATE POLICY worker_clients ON clients FOR ALL TO pd_worker
  USING (firm_id = ctx_firm() AND id = ctx_client()) WITH CHECK (firm_id = ctx_firm() AND id = ctx_client());
