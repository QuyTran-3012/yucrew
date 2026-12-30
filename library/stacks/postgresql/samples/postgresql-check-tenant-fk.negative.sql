-- library-expected: 23503
CREATE TABLE document (
 tenant_id integer NOT NULL,
 id integer NOT NULL,
 title text NOT NULL,
 PRIMARY KEY (tenant_id, id)
);
CREATE TABLE annotation (
 id integer PRIMARY KEY,
 tenant_id integer NOT NULL,
 document_id integer NOT NULL,
 FOREIGN KEY (tenant_id, document_id) REFERENCES document (tenant_id, id)
);
INSERT INTO document VALUES (1, 10, 'Contract');
INSERT INTO annotation VALUES (1, 2, 10);
