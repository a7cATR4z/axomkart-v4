
-- ============================================================
-- Revision 0002_gst_supply: domestic IGST, sale-time GST snapshot and 0% classification (GST Design Rev 3).
-- Additive only. The 0001 text above is unchanged (kept byte for byte as schema_0001_frozen.sql).
-- ============================================================
ALTER TABLE customers ADD COLUMN delivery_address TEXT;
ALTER TABLE customers ADD COLUMN delivery_state_code TEXT;
-- taxable = rate above 0; the other classes = rate 0. NULL on a 0% item = unresolved until a person classifies it.
ALTER TABLE items ADD COLUMN tax_class TEXT CHECK (tax_class IS NULL OR tax_class IN ('taxable','nil_rated','exempt','non_gst'));
UPDATE items SET tax_class = 'taxable' WHERE gst_rate_bp > 0;
-- Saved on bills that carry a GST snapshot; all NULL on legacy lines (never backfilled).
ALTER TABLE bill_lines ADD COLUMN tax_class TEXT CHECK (tax_class IS NULL OR tax_class IN ('taxable','nil_rated','exempt','non_gst'));
ALTER TABLE bill_lines ADD COLUMN uqc_code TEXT;
ALTER TABLE bill_lines ADD COLUMN unit_label TEXT;

CREATE TABLE bill_gst (                                       -- one row per bill billed under the GST rules; never edited
  bill_id INTEGER PRIMARY KEY REFERENCES bills(id),
  rules_version INTEGER NOT NULL,
  supply_route TEXT NOT NULL CHECK (supply_route IN ('pickup','delivery')),
  supply_type TEXT NOT NULL CHECK (supply_type IN ('intra','inter')),
  pos_state_code TEXT NOT NULL CHECK (length(pos_state_code) = 2),
  shop_state_code TEXT NOT NULL CHECK (length(shop_state_code) = 2),
  shop_gstin TEXT NOT NULL CHECK (length(shop_gstin) = 15),
  recipient_type TEXT NOT NULL CHECK (recipient_type IN ('registered','unregistered')),
  recipient_name TEXT, recipient_address TEXT, recipient_gstin TEXT, recipient_state_code TEXT,
  delivery_address TEXT, delivery_state_code TEXT,
  CHECK ((supply_type = 'inter') = (pos_state_code <> shop_state_code)),
  CHECK ((recipient_type = 'registered') = (recipient_gstin IS NOT NULL)),
  CHECK (recipient_type = 'unregistered' OR (length(recipient_gstin) = 15 AND recipient_name IS NOT NULL
         AND recipient_address IS NOT NULL AND recipient_state_code = substr(recipient_gstin, 1, 2))),
  CHECK (supply_route = 'pickup' OR (delivery_address IS NOT NULL AND delivery_state_code IS NOT NULL))
);
CREATE TRIGGER bill_gst_only_open BEFORE INSERT ON bill_gst
WHEN COALESCE((SELECT status FROM bills WHERE id = NEW.bill_id), '') <> 'open'
  OR EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.bill_id)
BEGIN SELECT RAISE(ABORT,'A GST snapshot can only be added once, while the bill is open'); END;
CREATE TRIGGER bill_gst_no_update BEFORE UPDATE ON bill_gst BEGIN SELECT RAISE(ABORT,'GST snapshots are immutable'); END;
CREATE TRIGGER bill_gst_no_delete BEFORE DELETE ON bill_gst BEGIN SELECT RAISE(ABORT,'GST snapshots cannot be deleted'); END;

-- Cutover switch: absent = legacy behaviour. Written once, never changed or removed.
CREATE TRIGGER gst_cutover_insert BEFORE INSERT ON settings
WHEN NEW.key = 'gst_cutover_at' AND (EXISTS (SELECT 1 FROM settings WHERE key = 'gst_cutover_at')
     OR NEW.value IS NULL OR NEW.value NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9]')
BEGIN SELECT RAISE(ABORT,'The GST cutover is written once, as YYYY-MM-DD HH:MM:SS'); END;
CREATE TRIGGER gst_cutover_no_update BEFORE UPDATE ON settings
WHEN OLD.key = 'gst_cutover_at' OR NEW.key = 'gst_cutover_at'
BEGIN SELECT RAISE(ABORT,'The GST cutover cannot be changed'); END;
CREATE TRIGGER gst_cutover_no_delete BEFORE DELETE ON settings
WHEN OLD.key = 'gst_cutover_at'
BEGIN SELECT RAISE(ABORT,'The GST cutover cannot be removed'); END;

-- Checked when a bill is posted, so the snapshot and the lines may be inserted in either order.
CREATE TRIGGER bills_gst_post_check BEFORE UPDATE ON bills
WHEN OLD.status = 'open' AND NEW.status = 'posted' AND (
     ( EXISTS (SELECT 1 FROM settings WHERE key = 'gst_cutover_at' AND NEW.bill_at >= value)
       AND NOT EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.id) )
  OR EXISTS (SELECT 1 FROM bill_gst g JOIN bill_lines l ON l.bill_id = g.bill_id WHERE g.bill_id = NEW.id AND (
        (g.supply_type = 'inter' AND (l.cgst <> 0 OR l.sgst <> 0))
     OR (g.supply_type = 'intra' AND (l.igst <> 0 OR l.cgst <> l.sgst))
     OR (l.gst_rate_bp > 0 AND COALESCE(l.tax_class, '') <> 'taxable')
     OR (l.gst_rate_bp = 0 AND COALESCE(l.tax_class, '') = 'taxable'))) )
BEGIN SELECT RAISE(ABORT,'GST snapshot is missing or does not match the bill lines'); END;

-- A return of a snapshot bill must add up head by head and use the heads of the original sale.
CREATE TRIGGER sr_gst_post_check BEFORE UPDATE ON sales_returns
WHEN OLD.status = 'open' AND NEW.status = 'posted' AND EXISTS (SELECT 1 FROM bill_gst WHERE bill_id = NEW.bill_id) AND (
     (SELECT COALESCE(SUM(taxable),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.taxable
  OR (SELECT COALESCE(SUM(cgst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.cgst
  OR (SELECT COALESCE(SUM(sgst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.sgst
  OR (SELECT COALESCE(SUM(igst),0) FROM sales_return_lines WHERE return_id = NEW.id) <> NEW.igst
  OR EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id = NEW.bill_id AND (
        (g.supply_type = 'inter' AND (NEW.cgst <> 0 OR NEW.sgst <> 0)) OR (g.supply_type = 'intra' AND NEW.igst <> 0))) )
BEGIN SELECT RAISE(ABORT,'Return tax heads do not match its lines or the original sale'); END;

CREATE TRIGGER items_tax_class_insert BEFORE INSERT ON items
WHEN (NEW.tax_class = 'taxable' AND NEW.gst_rate_bp <= 0) OR (NEW.tax_class IN ('nil_rated','exempt','non_gst') AND NEW.gst_rate_bp <> 0)
BEGIN SELECT RAISE(ABORT,'Item tax class does not agree with its GST rate'); END;
CREATE TRIGGER items_tax_class_update BEFORE UPDATE ON items
WHEN (NEW.tax_class = 'taxable' AND NEW.gst_rate_bp <= 0) OR (NEW.tax_class IN ('nil_rated','exempt','non_gst') AND NEW.gst_rate_bp <> 0)
BEGIN SELECT RAISE(ABORT,'Item tax class does not agree with its GST rate'); END;
