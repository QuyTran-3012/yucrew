CREATE TABLE account (id text PRIMARY KEY, external_key text NOT NULL CONSTRAINT uq_account_external_key UNIQUE, balance numeric(20,2) NOT NULL CONSTRAINT ck_account_balance CHECK (balance >= 0));
CREATE TABLE entry (id text PRIMARY KEY, account_id text NOT NULL CONSTRAINT fk_entry_account REFERENCES account(id));
