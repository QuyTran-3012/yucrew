-- library-expected: 23502
CREATE TABLE order_line (
 id integer PRIMARY KEY,
 product text NOT NULL,
 quantity integer NOT NULL CHECK (quantity > 0),
 unit_price numeric NOT NULL CHECK (unit_price > 0)
);
INSERT INTO order_line VALUES (1, 'Notebook', 2, 12);
-- Các dòng sau thuộc cùng đơn hàng.
-- Số lượng chỉ được biết khi đặt hàng.
INSERT INTO order_line VALUES (2, 'Pen', NULL, 3);
