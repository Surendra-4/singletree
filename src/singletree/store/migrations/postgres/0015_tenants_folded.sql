-- A tenant's name as `str.casefold` gives it and its email as `emails.compared` gives it, so that
-- a sign-in finds its tenant and the admin page sorts and searches the users by an index. No SQL
-- function folds case as Python does, so the store writes both, and after this file fills them
-- for the tenants already there. Compared bytewise, which is the order of code points.
ALTER TABLE tenants
    ADD COLUMN name_folded TEXT COLLATE "C",
    ADD COLUMN email_compared TEXT COLLATE "C";

CREATE INDEX tenants_by_email ON tenants (email_compared, created_at, id);
CREATE INDEX tenants_by_name ON tenants (name_folded, id);
CREATE INDEX tenants_by_creation ON tenants (created_at, id);
-- A page of users counts the keys of each of its users.
CREATE INDEX api_keys_by_tenant ON api_keys (tenant_id);
