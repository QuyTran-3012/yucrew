CREATE TABLE document (
 id integer PRIMARY KEY,
 tenant_id integer NOT NULL,
 title text NOT NULL
);
CREATE TABLE annotation (
 id integer PRIMARY KEY,
 document_id integer NOT NULL REFERENCES document (id),
 body text NOT NULL
);
INSERT INTO document VALUES (10, 1, 'Contract');
INSERT INTO annotation VALUES (1, 10, 'Reviewed');
