CREATE TABLE accounts (id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, balance numeric(18,2) NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now(), CONSTRAINT accounts_name_nonempty CHECK (length(name) > 0));
CREATE UNIQUE INDEX accounts_name_uidx ON accounts(name);
CREATE TABLE events (id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, account_id integer NOT NULL REFERENCES accounts(id), label text NOT NULL);
