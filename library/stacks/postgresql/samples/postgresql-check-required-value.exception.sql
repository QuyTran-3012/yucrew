-- Bản nháp được phép chưa có số lượng.
CREATE TABLE order_line (
 id integer PRIMARY KEY,
 product text NOT NULL,
 quantity integer CHECK (quantity > 0),
 unit_price numeric NOT NULL CHECK (unit_price > 0)
);
INSERT INTO order_line VALUES (1, 'Notebook', 2, 12);
INSERT INTO order_line VALUES (2, 'Pen', NULL, 3);
-- Bản nháp được hoàn tất sau.
