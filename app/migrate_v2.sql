-- Migration v2: enforce immutability of posted floor documents.
-- Uses IF NOT EXISTS so applying it to a database is safe and repeatable.

CREATE TRIGGER IF NOT EXISTS trg_receipts_no_update BEFORE UPDATE ON purchase_receipts
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_receipts_no_delete BEFORE DELETE ON purchase_receipts
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipts is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_receipt_lines_no_update BEFORE UPDATE ON purchase_receipt_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipt_lines is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_receipt_lines_no_delete BEFORE DELETE ON purchase_receipt_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipt_lines is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_shipments_no_update BEFORE UPDATE ON shipments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipments is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_shipments_no_delete BEFORE DELETE ON shipments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipments is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_shipment_lines_no_update BEFORE UPDATE ON shipment_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipment_lines is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_shipment_lines_no_delete BEFORE DELETE ON shipment_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipment_lines is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_returns_no_update BEFORE UPDATE ON returns
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'returns is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_returns_no_delete BEFORE DELETE ON returns
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'returns is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_transfers_no_update BEFORE UPDATE ON stock_transfers
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_transfers is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_transfers_no_delete BEFORE DELETE ON stock_transfers
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_transfers is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_adjustments_no_update BEFORE UPDATE ON stock_adjustments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_adjustments is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_adjustments_no_delete BEFORE DELETE ON stock_adjustments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_adjustments is append-only'); END;
