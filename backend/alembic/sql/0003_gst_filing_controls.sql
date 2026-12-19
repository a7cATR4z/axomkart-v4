
-- ============================================================
-- Revision 0003_gst_filing_controls: audited classification of posted 0% lines and the filed-period record (Rev 3 section 9).
-- ============================================================
CREATE TABLE gst_filed_periods (                              -- append-only; a wrong entry is superseded, never edited
  id INTEGER PRIMARY KEY,
  return_type TEXT NOT NULL CHECK (return_type IN ('GSTR-1','GSTR-3B')),
  period_start TEXT NOT NULL, period_end TEXT NOT NULL,
  filed_on TEXT NOT NULL, arn TEXT,
  totals_json TEXT NOT NULL,
  unresolved_at_filing INTEGER NOT NULL CHECK (unresolved_at_filing >= 0),
  recorded_by INTEGER NOT NULL REFERENCES users(id),
  recorded_at TEXT NOT NULL,
  supersedes_id INTEGER REFERENCES gst_filed_periods(id),
  CHECK (period_start <= period_end)
);
CREATE TRIGGER gst_filed_locked BEFORE INSERT ON gst_filed_periods
WHEN COALESCE((SELECT value FROM settings WHERE key = 'period_locked_through'), '') < NEW.period_end
BEGIN SELECT RAISE(ABORT,'Lock the period through its end date before recording it as filed'); END;
CREATE TRIGGER gst_filed_one_live BEFORE INSERT ON gst_filed_periods
WHEN EXISTS (SELECT 1 FROM gst_filed_periods f WHERE f.return_type = NEW.return_type
             AND f.period_start <= NEW.period_end AND f.period_end >= NEW.period_start
             AND f.id IS NOT NEW.supersedes_id
             AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id))
BEGIN SELECT RAISE(ABORT,'This period is already recorded as filed; supersede that record instead'); END;
CREATE TRIGGER gst_filed_supersedes_live BEFORE INSERT ON gst_filed_periods
WHEN NEW.supersedes_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM gst_filed_periods f
                 WHERE f.id = NEW.supersedes_id
                   AND f.return_type = NEW.return_type
                   AND f.period_start = NEW.period_start
                   AND f.period_end = NEW.period_end
                   AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id))
BEGIN SELECT RAISE(ABORT,'A filed period may only be superseded by a live record for the same return type and period'); END;
CREATE TRIGGER gst_filed_no_replace BEFORE INSERT ON gst_filed_periods
WHEN EXISTS (SELECT 1 FROM gst_filed_periods WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Filed records are never replaced'); END;
CREATE TRIGGER gst_filed_no_update BEFORE UPDATE ON gst_filed_periods BEGIN SELECT RAISE(ABORT,'Filed records are never edited'); END;
CREATE TRIGGER gst_filed_no_delete BEFORE DELETE ON gst_filed_periods BEGIN SELECT RAISE(ABORT,'Filed records are never deleted'); END;

CREATE TABLE gst_line_reclass (                               -- append-only corrections; the sale line is never edited
  id INTEGER PRIMARY KEY,
  bill_line_id INTEGER NOT NULL REFERENCES bill_lines(id),
  old_class TEXT CHECK (old_class IS NULL OR old_class IN ('nil_rated','exempt','non_gst')),
  new_class TEXT NOT NULL CHECK (new_class IN ('nil_rated','exempt','non_gst')),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL,
  batch_ref TEXT NOT NULL
);
CREATE TRIGGER gst_reclass_eligible BEFORE INSERT ON gst_line_reclass
WHEN NOT EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id AND b.status = 'posted'
                 JOIN bill_gst g ON g.bill_id = b.id
                 WHERE l.id = NEW.bill_line_id AND l.gst_rate_bp = 0 AND COALESCE(l.tax_class, '') <> 'taxable')
BEGIN SELECT RAISE(ABORT,'Only a 0% line of a posted GST bill can be classified'); END;
CREATE TRIGGER gst_reclass_filed BEFORE INSERT ON gst_line_reclass
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id
                 WHERE l.id = NEW.bill_line_id AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 WHERE rl.bill_line_id = NEW.bill_line_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The line belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_reclass_no_replace BEFORE INSERT ON gst_line_reclass
WHEN EXISTS (SELECT 1 FROM gst_line_reclass WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Classification records are never replaced'); END;
CREATE TRIGGER gst_reclass_no_update BEFORE UPDATE ON gst_line_reclass BEGIN SELECT RAISE(ABORT,'Classification records are never edited'); END;
CREATE TRIGGER gst_reclass_no_delete BEFORE DELETE ON gst_line_reclass BEGIN SELECT RAISE(ABORT,'Classification records are never deleted'); END;

-- Reports read the class of a sale line here: the latest correction, else the class saved with the sale.
CREATE VIEW gst_effective_line_class AS
SELECT l.id AS bill_line_id,
       COALESCE((SELECT c.new_class FROM gst_line_reclass c WHERE c.bill_line_id = l.id ORDER BY c.id DESC LIMIT 1),
                l.tax_class) AS tax_class
FROM bill_lines l;
