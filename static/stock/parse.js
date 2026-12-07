// Reads a Titan portal report (closing stock or CRO-wise sales) into compact rows.
// Customer names and phone numbers are never read, so they never leave the manager's device.
(function (root) {
  const clean = (v) => (v == null ? '' : String(v).trim());
  const num = (v) => {
    if (v == null || v === '') return 0;
    const n = typeof v === 'number' ? v : parseFloat(String(v).replace(/,/g, ''));
    return Number.isFinite(n) ? n : 0;
  };
  const ymd = (v) => {
    if (v == null || v === '') return '';
    if (typeof v === 'number' && v > 19000000) { const s = String(Math.round(v)); return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`; }
    if (typeof v === 'number') { const d = new Date(Math.round((v - 25569) * 86400000)); return d.toISOString().slice(0, 10); }
    const s = clean(v);
    if (/^\d{8}$/.test(s)) return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
    const m = s.match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})/);
    if (m) return `${m[3]}-${m[2].padStart(2, '0')}-${m[1].padStart(2, '0')}`;
    return s.slice(0, 10);
  };

  function sheetRows(XLSX, data) {
    const wb = XLSX.read(data, { type: 'array', cellDates: false });
    // Use the first sheet whose header row we recognise.
    for (const name of wb.SheetNames) {
      const grid = XLSX.utils.sheet_to_json(wb.Sheets[name], { header: 1, raw: true, defval: null, blankrows: false });
      for (let i = 0; i < Math.min(grid.length, 15); i++) {
        const head = (grid[i] || []).map(clean);
        const kind = detect(head);
        if (kind) return { kind, head, body: grid.slice(i + 1), sheet: name };
      }
    }
    return null;
  }

  function detect(head) {
    const h = new Set(head.map((x) => x.toUpperCase()));
    if (h.has('SHELF AGE') && h.has('INVENTORY AT SITE') && h.has('SKU')) return 'buffer';  // only to say it is no longer used
    if (h.has('CRO NAME') && h.has('INVDATE') && h.has('ITEMNUMBER')) return 'sales';
    if (h.has('ITEMNUMBER') && h.has('QTY') && (h.has('TOTALUCP') || h.has('UCP')) && !h.has('INVDATE')) return 'stock';
    return null;
  }

  function parse(XLSX, data) {
    const s = sheetRows(XLSX, data);
    if (!s) return { error: "This doesn't look like a closing stock or CRO-wise sales report from the Titan portal." };
    if (s.kind === 'buffer') return { error: "This is Titan's buffer report, which the site no longer uses. Shelf ages now come from the weekly alignment report: upload it on the Orders page." };
    const idx = {};
    s.head.forEach((k, i) => { const u = k.toUpperCase(); if (!(u in idx)) idx[u] = i; });
    const g = (r, k) => (idx[k] == null ? null : r[idx[k]]);
    const rows = [];
    const codes = {};
    let reportDate = '';
    if (s.kind === 'stock') {
      for (const r of s.body) {
        const sku = clean(g(r, 'ITEMNUMBER')); if (!sku) continue;
        const qty = num(g(r, 'QTY')); const ucp = num(g(r, 'UCP'));
        const total = idx['TOTALUCP'] != null ? num(g(r, 'TOTALUCP')) : qty * ucp;
        const code = clean(g(r, 'STORE CODE')).toUpperCase(); if (code) codes[code] = (codes[code] || 0) + 1;
        if (!reportDate) reportDate = ymd(g(r, 'DATE'));
        rows.push({ sku, desc: clean(g(r, 'ITEMDESCRIPTION')).slice(0, 80), brand: clean(g(r, 'BRAND')), qty, ucp, value: total });
      }
    } else if (s.kind === 'sales') {
      for (const r of s.body) {
        const sku = clean(g(r, 'ITEMNUMBER')); if (!sku) continue;
        const code = clean(g(r, 'STORE CODE')).toUpperCase(); if (code) codes[code] = (codes[code] || 0) + 1;
        rows.push({
          sku, date: ymd(g(r, 'INVDATE')), type: clean(g(r, 'TRANS_TYPE')) || 'INV',
          brand: clean(g(r, 'BRANDNAME')) || clean(g(r, 'BRAND')), brand_code: clean(g(r, 'BRAND')),
          cro: clean(g(r, 'CRO NAME')), qty: num(g(r, 'QTY')), mrp: num(g(r, 'UCP')), net: num(g(r, 'NETAMOUNT')),
        });
      }
      const ds = rows.map((x) => x.date).filter(Boolean).sort();
      reportDate = ds.length ? `${ds[0]} to ${ds[ds.length - 1]}` : '';
    }
    const storeCode = Object.entries(codes).sort((a, b) => b[1] - a[1]).map((e) => e[0])[0] || '';
    return { kind: s.kind, storeCode, reportDate, rows };
  }

  const api = { parse, detect };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.TitanParse = api;
})(typeof window !== 'undefined' ? window : globalThis);
