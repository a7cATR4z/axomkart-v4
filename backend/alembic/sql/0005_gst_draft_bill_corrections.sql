
-- ============================================================
-- Revision 0005_gst_draft_bill_corrections: audited draft-only bill-level corrections for the GSTR-1 preview.
-- Currently whitelisted: recipient_gstin (buyer GSTIN as serialized into B2B/CDNR). Posted bills, snapshots,
-- journals and issued documents are never edited - the exporter overlays the latest correction at build time.
-- ============================================================
CREATE TABLE gst_draft_bill_corrections (                       -- append-only; a wrong correction is superseded by a newer row
  id INTEGER PRIMARY KEY,
  bill_id INTEGER NOT NULL REFERENCES bills(id),
  field_name TEXT NOT NULL CHECK (field_name IN ('recipient_gstin')),
  old_value TEXT,
  new_value TEXT NOT NULL CHECK (length(trim(new_value)) > 0),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL
);
CREATE TRIGGER gst_draft_bill_corr_eligible BEFORE INSERT ON gst_draft_bill_corrections
WHEN NOT EXISTS (SELECT 1 FROM bills b JOIN bill_gst g ON g.bill_id = b.id
                 WHERE b.id = NEW.bill_id AND b.status = 'posted')
BEGIN SELECT RAISE(ABORT,'Only a posted GST bill can be draft-corrected'); END;
CREATE TRIGGER gst_draft_bill_corr_filed BEFORE INSERT ON gst_draft_bill_corrections
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE f.return_type = 'GSTR-1'
    AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bills b WHERE b.id = NEW.bill_id
                 AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 JOIN bill_lines bl ON bl.id = rl.bill_line_id
                 WHERE bl.bill_id = NEW.bill_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The bill belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_draft_bill_corr_no_replace BEFORE INSERT ON gst_draft_bill_corrections
WHEN EXISTS (SELECT 1 FROM gst_draft_bill_corrections WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never replaced'); END;
CREATE TRIGGER gst_draft_bill_corr_no_update BEFORE UPDATE ON gst_draft_bill_corrections BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never edited'); END;
CREATE TRIGGER gst_draft_bill_corr_no_delete BEFORE DELETE ON gst_draft_bill_corrections BEGIN SELECT RAISE(ABORT,'Draft bill corrections are never deleted'); END;

-- The exporter reads the draft-effective recipient GSTIN here: latest correction, else the sale-time snapshot.
CREATE VIEW gst_draft_bill_values AS
SELECT b.id AS bill_id,
       COALESCE((SELECT c.new_value FROM gst_draft_bill_corrections c WHERE c.bill_id = b.id ORDER BY c.id DESC LIMIT 1),
                g.recipient_gstin) AS recipient_gstin
FROM bills b JOIN bill_gst g ON g.bill_id = b.id;
