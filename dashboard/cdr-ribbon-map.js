(function () {
  'use strict';

  /** Maps flattened local CDR rate rows to ribbon tier rows matching AustralianRates public UI. */

  function lower(value) {
    return String(value == null ? '' : value).trim().toLowerCase();
  }

  /** Mirror cdr_ribbon_normalize.normalize_rate_structure_group for legacy export rows. */
  function rateStructureGroupFromText(raw) {
    var ribbon = window.AR && window.AR.ribbon;
    if (ribbon && typeof ribbon.ribbonRateStructureGroupValue === 'function') {
      var grouped = ribbon.ribbonRateStructureGroupValue(raw);
      if (grouped === 'variable' || grouped === 'fixed') return grouped;
    }
    var value = lower(raw);
    if (!value) return '';
    if (value === 'variable' || /^variable\b/.test(value) || /^bundle[_-]?discount[_-]?variable\b/.test(value)) {
      return 'variable';
    }
    if (value === 'fixed' || /^fixed\b/.test(value)) return 'fixed';
    if (fixedTermYearsFromText(raw)) return 'fixed';
    var head = value.split(/\s+/)[0] || '';
    if (head === 'variable' || head === 'var') return 'variable';
    if (head === 'fixed') return 'fixed';
    if (/\bvariable\b/.test(value.slice(0, 96)) && !/^fixed\b/.test(value)) return 'variable';
    return '';
  }

  function fixedTermYearsFromText(raw) {
    var ribbon = window.AR && window.AR.ribbon;
    if (ribbon && typeof ribbon.ribbonFixedRateTermValue === 'function') {
      return String(ribbon.ribbonFixedRateTermValue(raw) || '').trim();
    }
    var value = lower(raw);
    if (!value || value === 'variable') return '';
    var m = value.match(/^fixed_(\d+)yr$/) || value.match(/fixed[^0-9]*(\d+)/) || value.match(/\bp(\d+)y\b/);
    return m ? String(Number(m[1])) : '';
  }

  function tdRateStructureGroupFromText(raw, depositKind) {
    var kind = lower(depositKind);
    if (kind === 'base' || kind === 'bonus' || kind === 'introductory' || kind === 'bundle' || kind === 'total') {
      return kind;
    }
    var value = lower(raw);
    if (!value) return 'base';
    if (value.indexOf('intro') >= 0) return 'introductory';
    if (value.indexOf('bonus') >= 0) return 'bonus';
    if (value.indexOf('bundle') >= 0) return 'bundle';
    if (value.indexOf('total') >= 0) return 'total';
    var grouped = rateStructureGroupFromText(value);
    return grouped || kind || 'base';
  }

  function parseJson(str, fallback) {
    if (!str) return fallback;
    try {
      return JSON.parse(str);
    } catch (_err) {
      return fallback;
    }
  }

  function trimProduct(name) {
    var ribbon = window.AR && window.AR.ribbon;
    if (ribbon && ribbon.ribbonTrimProductName) return ribbon.ribbonTrimProductName(name);
    return String(name || '').trim();
  }

  var INCOME_PLUS_MONTHLY_DISCLOSURE = 'make a regular income on your savings with interest paid monthly.';
  var INVESTMENT_PLUS_DISCLOSURE = 'make a solid return on your investment with interest paid on maturity or annually if your term is greater than 12 months.';
  var TD_PAYMENT_FREQUENCIES = Object.freeze({
    P14D: 'fortnightly', P2W: 'fortnightly',
    P28D: 'four_weekly', P4W: 'four_weekly',
    P1M: 'monthly', P3M: 'quarterly', P6M: 'semi_annually',
    P12M: 'annually', P1Y: 'annually',
  });

  function validTermMonths(value) {
    return Number.isFinite(value) && value > 0 && value <= 1200 ? value : null;
  }

  function daysInMonths(days) {
    if (!Number.isFinite(days) || days <= 0) return null;
    return validTermMonths(days < 30 ? days / 30 : Math.round(days / 30));
  }

  function parseTermMonths(duration) {
    var t = String(duration == null ? '' : duration).trim().toUpperCase();
    var compound = t.match(/^P(\d{1,4})Y(\d{1,2})M$/);
    if (compound) {
      var years = Number(compound[1]);
      var trailingMonths = Number(compound[2]);
      return trailingMonths < 12 ? validTermMonths(years * 12 + trailingMonths) : null;
    }
    var isoMatch = t.match(/^P(\d+)([DMYW])$/);
    if (isoMatch) {
      var n = Number(isoMatch[1]);
      var unit = isoMatch[2];
      if (!Number.isFinite(n) || n <= 0) return null;
      if (unit === 'M') return validTermMonths(n);
      if (unit === 'D') return daysInMonths(n);
      if (unit === 'Y') return validTermMonths(n * 12);
      if (unit === 'W') return daysInMonths(n * 7);
    }
    var monthMatch = t.match(/(\d+)\s*(?:MONTH|MTH|MO)/i);
    if (monthMatch) return validTermMonths(Number(monthMatch[1]));
    var dayMatch = t.match(/(\d+)\s*DAY/i);
    if (dayMatch) return daysInMonths(Number(dayMatch[1]));
    var yearMatch = t.match(/(\d+)\s*YEAR/i);
    if (yearMatch) return validTermMonths(Number(yearMatch[1]) * 12);
    return validTermMonths(Number(t));
  }

  var tdRateBasis = ' interest rates expressed as annual percentage rates. the interest rates shown are for an amount of ' +
    '$500 to $3,000,000 for personal customers. for commercial customers the interest rates shown are ' +
    'for an amount of $500 to $1,000,000.';

  function confirmedPayment(value, item, appType, frequency) {
    var text = lower(value).replace(/\s+/g, ' ');
    var explicitPeriodic = {
      'a term deposit that pays interest annually': 'annually',
      'these rates only apply to retail deposits and are offered if the member nominates for interest to be paid monthly.': 'monthly',
    }[text];
    if (explicitPeriodic && appType === 'periodic' && TD_PAYMENT_FREQUENCIES[frequency] === explicitPeriodic) return explicitPeriodic;
    var term = /^P([1-9]\d{0,3})([MY])$/.exec(String(item.additionalValue || '').toUpperCase());
    if (!term) return null;
    var months = Number(term[1]) * (term[2] === 'Y' ? 12 : 1);
    var balance = /^balance \$[\d,]+ (?:or more|to \$[\d,]+) - i\d+ interest paid (every month|monthly|every 6 months|at maturity)$/.exec(text);
    var period = /^(\d{1,4})(?: to less than (\d{1,4}))? months?(?: special)? - interest paid (on maturity|annually|6 monthly and on maturity)$/.exec(text);
    var phrase;
    if (balance) {
      phrase = balance[1];
    } else if (period && Number(period[1]) === months && (!period[2] || months < Number(period[2]))) {
      phrase = period[3];
    } else if (text.endsWith(tdRateBasis)) {
      var clause = /^(?:(\d{1,4}) months )?interest paid (monthly|annually|at maturity)\.$/.exec(text.slice(0, -tdRateBasis.length));
      if (!clause || (clause[1] && Number(clause[1]) !== months)) return null;
      phrase = clause[2];
    } else {
      return null;
    }
    var labels = { 'every month': 'monthly', monthly: 'monthly', 'every 6 months': 'semi_annually',
      '6 monthly and on maturity': 'semi_annually', annually: 'annually', 'on maturity': 'at_maturity', 'at maturity': 'at_maturity' };
    var label = labels[phrase];
    if (label === 'at_maturity') {
      // Day and week durations use an approximation in parseTermMonths.
      var sameTerm = /^P\d+(?:M|Y(?:\d+M)?)$/.test(frequency) && parseTermMonths(frequency) === months;
      return (appType === 'maturity' || appType === 'at_maturity') && (!frequency || sameTerm) ? label : null;
    }
    return appType === 'periodic' && TD_PAYMENT_FREQUENCIES[frequency] === label ? label : null;
  }

  function normalizeRepaymentType(text) {
    var t = lower(text);
    if (
      t.includes('interest only') ||
      t.includes('interest_only') ||
      t.includes('interestonly') ||
      /\binterest[_\s]*only[_\s]*(?:fixed|variable)?\b/.test(t)
    ) {
      return 'interest_only';
    }
    return 'principal_and_interest';
  }

  function tierForBoundary(percent) {
    var p = Number(percent);
    if (!Number.isFinite(p)) return 'lvr_unspecified';
    if (p > 0 && p <= 1) p = Number((p * 100).toFixed(4));
    if (p <= 60) return 'lvr_=60%';
    if (p <= 70) return 'lvr_60-70%';
    if (p <= 80) return 'lvr_70-80%';
    if (p <= 85) return 'lvr_80-85%';
    if (p <= 90) return 'lvr_85-90%';
    return 'lvr_90-95%';
  }

  // Mirror of cdr_ribbon_normalize.named_lvr_tier: LVR/LTV stated as a bare
  // number with plain or natural-language operators and no % sign — e.g.
  // "<60 LVR", ">90 LVR", "80 LVR", "LVR less than 70". Keep in sync with Python.
  var LVR_SIGNAL_RE = /(?<![a-z])(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)(?![a-z])/i;
  var LVR_NAME_RANGE = /(\d{1,3}(?:\.\d+)?)\s*%?\s*(?:-|to)\s*(\d{1,3}(?:\.\d+)?)\s*%?\s*(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)|(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)\s*:?\s*(\d{1,3}(?:\.\d+)?)\s*%?\s*(?:-|to)\s*(\d{1,3}(?:\.\d+)?)/i;
  var LVR_OP = '<=|>=|<|>|less[\\s_-]*than[\\s_-]*or[\\s_-]*equal[\\s_-]*to|greater[\\s_-]*than[\\s_-]*or[\\s_-]*equal[\\s_-]*to|less[\\s_-]*than|greater[\\s_-]*than|more[\\s_-]*than|no[\\s_-]*more[\\s_-]*than|at[\\s_-]*least|at[\\s_-]*most|under|below|over|above|from|max(?:imum)?|min(?:imum)?|up[\\s_-]*to';
  var LVR_LABEL = '(?:lvr|ltv|loan[\\s_-]*to[\\s_-]*value)';
  var LVR_NAME_OP = new RegExp('(?:(' + LVR_OP + ')\\s*)?(\\d{1,3}(?:\\.\\d+)?)\\s*%?\\s*' + LVR_LABEL + '|' + LVR_LABEL + '\\s*:?\\s*(?:(' + LVR_OP + ')\\s*)?(\\d{1,3}(?:\\.\\d+)?)', 'i');
  var LVR_TIER_ORDER = ['lvr_=60%', 'lvr_60-70%', 'lvr_70-80%', 'lvr_80-85%', 'lvr_85-90%', 'lvr_90-95%'];
  var LVR_LOWER_BOUND_OPS = {
    '>': 1, '>=': 1, 'over': 1, 'above': 1, 'greater than': 1,
    'greater than or equal to': 1, 'more than': 1, 'at least': 1, 'from': 1,
    'min': 1, 'minimum': 1,
  };

  function bumpTierUp(tier) {
    var i = LVR_TIER_ORDER.indexOf(tier);
    if (i < 0) return tier;
    return LVR_TIER_ORDER[Math.min(i + 1, LVR_TIER_ORDER.length - 1)];
  }

  function isLowerBoundOp(op) {
    var o = String(op || '').trim().toLowerCase().replace(/[\s_-]+/g, ' ');
    return !!LVR_LOWER_BOUND_OPS[o];
  }

  function namedLvrTier(text) {
    var t = lower(text);
    if (!t || !LVR_SIGNAL_RE.test(t)) return '';
    var r = t.match(LVR_NAME_RANGE);
    if (r) {
      var hi = r[2] != null ? r[2] : r[4];
      if (hi != null) return tierForBoundary(Number(hi));
    }
    var m = t.match(LVR_NAME_OP);
    if (m) {
      var op = m[1] != null ? m[1] : m[3];
      var num = m[2] != null ? m[2] : m[4];
      if (num != null) {
        var base = tierForBoundary(Number(num));
        return isLowerBoundOp(op) ? bumpTierUp(base) : base;
      }
    }
    return '';
  }

  function normalizeLvrTier(text, minLvr, maxLvr) {
    var hiFinite = Number.isFinite(Number(maxLvr));
    var loFinite = Number.isFinite(Number(minLvr));
    if (hiFinite || loFinite) {
      var hiRaw = hiFinite ? Number(maxLvr) : Number(minLvr);
      var hi = hiRaw;
      if (hi > 0 && hi <= 1) hi = Number((hi * 100).toFixed(4));
      return tierForBoundary(hi);
    }

    var t = lower(text);
    var range = t.match(/(\d{1,2}(?:\.\d+)?)\s*(?:-|to)\s*(\d{1,2}(?:\.\d+)?)\s*%/);
    if (range) {
      var hi2 = Number(range[2]);
      if (Number.isFinite(hi2)) return tierForBoundary(hi2);
    }

    var le = t.match(/(?:<=|under|up to|maximum|max)\s*(\d{1,2}(?:\.\d+)?)\s*%/);
    if (le) {
      var hi3 = Number(le[1]);
      if (Number.isFinite(hi3)) return tierForBoundary(hi3);
    }

    var anyPercent = t.match(/(\d{1,2}(?:\.\d+)?)\s*%/);
    if (anyPercent && (t.includes('lvr') || t.includes('loan to value') || t.includes('ltv'))) {
      var hi4 = Number(anyPercent[1]);
      if (Number.isFinite(hi4)) return tierForBoundary(hi4);
    }

    return 'lvr_unspecified';
  }

  function textHasLvrSignal(text) {
    var t = lower(text);
    return t.includes('lvr') || t.includes('loan to value') || t.includes('ltv');
  }

  function parseLvrBoundsFromTextBlob(text) {
    var t = lower(text);
    if (!t.trim() || !textHasLvrSignal(t)) return { min: null, max: null };
    var range = t.match(/(\d{1,3}(?:\.\d+)?)\s*(?:-|to)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (range) {
      var lo = Number(range[1]);
      var hi = Number(range[2]);
      if (Number.isFinite(lo) && Number.isFinite(hi)) return { min: lo, max: hi };
    }
    var le2 = t.match(/(?:<=|under|up to|maximum|max|below)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (le2) return { min: null, max: Number(le2[1]) };
    var ge = t.match(/(?:>=|over|above|from)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (ge) return { min: Number(ge[1]), max: null };
    var single = t.match(/(\d{1,3}(?:\.\d+)?)\s*%/);
    if (single) return { min: null, max: Number(single[1]) };
    return { min: null, max: null };
  }

  function resolveLvrTier(contextText, item, productConstraints) {
    if (invalidLvrBounds(item, productConstraints || [])) return { tier: 'lvr_unspecified', source: 'rate_structured' };
    var bounds = parseLvrBoundsFromRateItem(item, false);
    var min = bounds.min;
    var max = bounds.max;
    var source = 'none';
    var inclusive = bounds.inclusive !== false;
    var pb = parseLvrBoundsFromConstraints(productConstraints || []) || { min: null, max: null };
    if (min != null || max != null) {
      source = 'rate_structured';
    } else {
      var context = lvrContextBounds(contextText);
      if (context) {
        min = context.min; max = context.max; inclusive = context.inclusive;
        source = 'context_text';
      } else if (pb.min != null || pb.max != null) {
        min = pb.min;
        max = pb.max;
        source = 'product_constraints';
      }
    }
    if (min != null || max != null) {
      if (pb.min != null && (min == null || lvrPercent(pb.min) > lvrPercent(min))) inclusive = true;
      var lows = [min, pb.min].map(lvrPercent).filter(function (n) { return n != null; });
      var highs = [max, pb.max].map(lvrPercent).filter(function (n) { return n != null; });
      return { tier: lvrIntervalTier(lows.length ? Math.max.apply(null, lows) : null,
        highs.length ? Math.min.apply(null, highs) : null, inclusive), source: source };
    }
    if (textHasLvrSignal(contextText)) {
      // Operator-aware name parser FIRST so lower-bound forms ("over 80 LVR",
      // ">90 LVR") are not mis-read as upper bounds (mirror of Python, Codex PR #146).
      var named = namedLvrTier(contextText);
      if (named) return { tier: named, source: 'context_text' };
      var tier2 = normalizeLvrTier(contextText, null, null);
      if (tier2 !== 'lvr_unspecified') return { tier: tier2, source: 'context_text' };
      var ctx = parseLvrBoundsFromTextBlob(contextText);
      if (ctx.min != null || ctx.max != null) {
        var tier3 = normalizeLvrTier('', ctx.min, ctx.max);
        if (tier3 !== 'lvr_unspecified') return { tier: tier3, source: 'context_text' };
      }
    }
    if (productConstraints && productConstraints.length) {
      return { tier: 'lvr_unspecified', source: 'product_unparsed' };
    }
    return { tier: 'lvr_unspecified', source: source };
  }

  function parseNumeric(value) {
    if (value == null || value === '' || typeof value === 'boolean') return null;
    var n = Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function lvrPercent(value) {
    var n = parseNumeric(value);
    if (n == null || n < 0 || n > 100) return null;
    return Number((n > 0 && n <= 1 ? n * 100 : n).toFixed(4));
  }

  function invalidLvrBounds(item, productConstraints) {
    var tiers = Array.isArray(item.tiers) ? item.tiers : [];
    for (var i = 0; i < tiers.length; i++) {
      if (!tiers[i]) continue;
      var label = [tiers[i].name, tiers[i].unitOfMeasure, tiers[i].rateApplicationMethod].filter(Boolean).join(' ');
      if (!LVR_SIGNAL_RE.test(label)) continue;
      if (['minimumValue', 'maximumValue'].some(function (key) {
        var value = tiers[i][key]; return value != null && value !== '' && lvrPercent(value) == null;
      })) return true;
    }
    return (Array.isArray(item.constraints) ? item.constraints : []).concat(productConstraints).some(function (constraint) {
      if (!constraint || !LVR_SIGNAL_RE.test([constraint.constraintType, constraint.additionalInfo].filter(Boolean).join(' '))) return false;
      return ['additionalValue', 'minValue', 'maxValue'].some(function (key) {
        var value = constraint[key]; return value != null && value !== '' && lvrPercent(value) == null;
      });
    });
  }

  function lvrIntervalTier(lo, hi, inclusive) {
    if (lo == null && hi == null || hi != null && (hi <= 0 || lo != null &&
        (lo > hi || lo === hi && !inclusive))) return 'lvr_unspecified';
    if (lo == null || lo === 0) return hi != null ? 'lvr_=' + hi + '%' : 'lvr_unspecified';
    var bands = [[60, 70], [70, 80], [80, 85], [85, 90], [90, 95]];
    for (var i = 0; i < bands.length; i++) {
      if (hi === bands[i][1] && (inclusive && lo === bands[i][0] + 0.01 ||
          !inclusive && lo === bands[i][0])) return 'lvr_' + bands[i][0] + '-' + hi + '%';
    }
    return 'lvr_' + (inclusive ? '>=' : '>') + lo + (hi != null ? '-' + hi : '') + '%';
  }

  function lvrContextBounds(text, explicitOnly) {
    var t = lower(text);
    if (!LVR_SIGNAL_RE.test(t)) return null;
    var range = t.match(LVR_NAME_RANGE);
    if (range) return { min: Number(range[1] || range[3]), max: Number(range[2] || range[4]),
      inclusive: !Number.isInteger(Number(range[1] || range[3])) };
    var suffix = t.match(new RegExp('(\\d{1,3}(?:\\.\\d+)?)\\s*%?\\s*(?:or more|or above|and above|or greater)\\s*' + LVR_LABEL, 'i'));
    if (suffix) return { min: Number(suffix[1]), max: null, inclusive: true };
    var match = t.match(LVR_NAME_OP);
    if (!match) return null;
    var op = String(match[1] || match[3] || '').trim().replace(/[\s_-]+/g, ' ');
    var number = Number(match[2] || match[4]);
    if (/^\s*%?\s*(?:or more|or above|and above|or greater)/.test(t.slice(match.index + match[0].length)))
      return { min: number, max: null, inclusive: true };
    if (isLowerBoundOp(op)) return { min: number, max: null,
      inclusive: ['>=', 'greater than or equal to', 'at least', 'from', 'min', 'minimum'].includes(op) };
    if (explicitOnly && !op) return null;
    return { min: null, max: number, inclusive: true };
  }

  function parseLvrBoundsFromConstraints(constraints) {
    if (!Array.isArray(constraints)) return null;
    var min = null;
    var max = null;
    for (var i = 0; i < constraints.length; i += 1) {
      var c = constraints[i];
      var ctype = lower(c.constraintType || '');
      var info = lower(c.additionalInfo || '');
      if (
        !ctype.includes('lvr') &&
        !ctype.includes('loan to value') &&
        !ctype.includes('ltv') &&
        !info.includes('lvr') &&
        !info.includes('loan to value') &&
        !info.includes('ltv')
      ) {
        continue;
      }
      var additional = parseNumeric(c.additionalValue);
      var minValue = parseNumeric(c.minValue);
      var maxValue = parseNumeric(c.maxValue);
      if (ctype.includes('min')) {
        var low = lvrPercent(additional ?? minValue);
        if (low != null) min = Math.max(lvrPercent(min) ?? low, low) / 100;
      } else if (ctype.includes('max')) {
        var high = lvrPercent(additional ?? maxValue);
        if (high != null) max = Math.min(lvrPercent(max) ?? high, high) / 100;
      } else {
        var genericLow = lvrPercent(minValue), genericHigh = lvrPercent(maxValue ?? additional);
        if (genericLow != null) min = Math.max(lvrPercent(min) ?? genericLow, genericLow) / 100;
        if (genericHigh != null) max = Math.min(lvrPercent(max) ?? genericHigh, genericHigh) / 100;
      }
    }
    return min != null || max != null ? { min: min, max: max } : null;
  }

  function parseLvrBoundsFromRateItem(item, includeText) {
    var fromConstraints = parseLvrBoundsFromConstraints(Array.isArray(item.constraints) ? item.constraints : []);
    var bounds = fromConstraints || { min: null, max: null };

    var tiers = Array.isArray(item.tiers) ? item.tiers : [];
    for (var j = 0; j < tiers.length; j += 1) {
      var tier = tiers[j];
      var tierName = lower([tier.name, tier.unitOfMeasure, tier.rateApplicationMethod].filter(Boolean).join(' '));
      if (!LVR_SIGNAL_RE.test(tierName)) continue;
      var tmin = parseNumeric(tier.minimumValue);
      var tmax = parseNumeric(tier.maximumValue);
      var named = lvrContextBounds(String(tier.name || ''), tmin != null || tmax != null);
      var minimumInclusive = tmin != null || !named || named.inclusive;
      if (named) { tmin = tmin ?? named.min; tmax = tmax ?? named.max; }
      if (tmin != null) {
        var previous = lvrPercent(bounds.min), candidate = lvrPercent(tmin);
        if (previous == null || candidate > previous) bounds.inclusive = minimumInclusive;
        else if (candidate === previous && !minimumInclusive) bounds.inclusive = false;
        bounds.min = Math.max(previous ?? candidate, candidate) / 100;
      }
      if (tmax != null) bounds.max = Math.min(lvrPercent(bounds.max) ?? lvrPercent(tmax), lvrPercent(tmax)) / 100;
    }

    if (bounds.min != null || bounds.max != null) return bounds;

    if (includeText === false) return { min: null, max: null };
    var extra = [item.additionalValue, item.additionalInfo].filter(Boolean).join(' ');
    if (!extra) return { min: null, max: null };

    var t = lower(extra);
    var range = t.match(/(\d{1,3}(?:\.\d+)?)\s*(?:-|to)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (range) {
      var lo = Number(range[1]);
      var hi = Number(range[2]);
      if (Number.isFinite(lo) && Number.isFinite(hi)) return { min: lo, max: hi };
    }
    var le2 = t.match(/(?:<=|under|up to|maximum|max|below)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (le2) return { min: null, max: Number(le2[1]) };
    var ge = t.match(/(?:>=|over|above|from)\s*(\d{1,3}(?:\.\d+)?)\s*%?/);
    if (ge) return { min: Number(ge[1]), max: null };
    var single = t.match(/(\d{1,3}(?:\.\d+)?)\s*%/);
    if (single) return { min: null, max: Number(single[1]) };

    return { min: null, max: null };
  }

  function normalizeFeatureSet(text, annualFee) {
    var t = lower(text);
    if (
      t.includes('package') ||
      t.includes('advantage') ||
      t.includes('premium') ||
      t.includes('offset') ||
      (annualFee != null && annualFee > 0)
    ) {
      return 'premium';
    }
    return 'basic';
  }

  function parseTierBounds(rateRec) {
    var tiers = Array.isArray(rateRec.tiers) ? rateRec.tiers : [];
    for (var i = 0; i < tiers.length; i += 1) {
      var tier = tiers[i];
      var unit = String(tier.unitOfMeasure || '').toUpperCase();
      if (unit && unit !== 'DOLLAR' && unit !== 'AMOUNT') continue;
      var min = Number.isFinite(Number(tier.minimumValue)) ? Number(tier.minimumValue) : null;
      var max = Number.isFinite(Number(tier.maximumValue)) ? Number(tier.maximumValue) : null;
      if (min != null || max != null) return { min: min, max: max };
    }
    return { min: null, max: null };
  }

  function normalizeAccountType(text) {
    var t = lower(text);
    if (t.includes('at call') || t.includes('at_call')) return 'at_call';
    if (t.includes('savings') || t.includes('saver') || t.includes('save account')) return 'savings';
    if (t.includes('transaction') || t.includes('everyday') || t.includes('spending')) return 'transaction';
    return 'savings';
  }

  function paymentTextForTerm(value, duration) {
    var text = lower(value).replace(/\s+/g, ' ');
    var parts = /^(.*?) interest paid (.+)$/.exec(text);
    if (!parts) return text;
    var years = /^(\d+) years?$/.exec(parts[1]);
    var days = /^(\d+) - (\d+) days$/.exec(parts[1]);
    var term = String(duration || '').trim().toUpperCase();
    if ((years && term === 'P' + years[1] + 'Y') ||
        (days && term === 'P' + days[1] + 'D - P' + days[2] + 'D')) {
      return 'interest paid ' + parts[2];
    }
    return text;
  }

  function normalizeDepositRateType(raw) {
    var t = lower(raw);
    if (t.includes('bonus')) return 'bonus';
    if (t.includes('introductory') || t.includes('intro')) return 'introductory';
    if (t.includes('bundle') || t.includes('bundled')) return 'bundle';
    if (t.includes('total')) return 'total';
    return 'base';
  }

  function productPaymentDisclosure(description, appType, cadence, termMonths, rateTerm) {
    if (appType !== 'maturity' && appType !== 'at_maturity') return null;
    if (lower(description) === INCOME_PLUS_MONTHLY_DISCLOSURE && cadence === 'monthly') return 'monthly';
    if (lower(description) === INVESTMENT_PLUS_DISCLOSURE && cadence === 'annually' &&
        Number.isInteger(termMonths) && termMonths > 12 && termMonths <= 36 &&
        lower(rateTerm) === 'p' + termMonths + 'm') return 'annually';
    return null;
  }

  function durationOrder(interval, term) {
    function parts(value) {
      var text = String(value || '').trim().toUpperCase();
      if (/^P\d+Y\d+M$/.test(text)) {
        var months = parseTermMonths(text);
        return months ? { unit: 'month', count: months } : null;
      }
      var match = /^P(\d{1,4})([DMWY])$/.exec(text);
      if (!match || !Number(match[1])) return null;
      var unit = match[2];
      return { unit: 'DW'.includes(unit) ? 'day' : 'month', count: Number(match[1]) * ({W: 7, Y: 12}[unit] || 1) };
    }
    var a = parts(interval), b = parts(term);
    return a && b && a.unit === b.unit ? a.count - b.count : null;
  }

  function normalizeInterestPayment(item, termMonths, productDescription) {
    var appType = lower(item.applicationType);
    var frequency = String(item.applicationFrequency || '').trim().toUpperCase().replace(/^P0+(?=[1-9]\d*[DMWY]$)/, 'P');
    var cadence = TD_PAYMENT_FREQUENCIES[frequency];
    var labels = { fortnightly: 'fortnightly', 'every 14 days': 'fortnightly', 'four weekly': 'four_weekly',
      'four-weekly': 'four_weekly', 'every 28 days': 'four_weekly', monthly: 'monthly', quarterly: 'quarterly', annually: 'annually', 'half yearly': 'semi_annually',
      'half-yearly': 'semi_annually', 'semi-annually': 'semi_annually', '6 monthly': 'semi_annually', 'at maturity': 'at_maturity', 'on maturity': 'at_maturity' };
    var texts = [item.additionalInfo].concat((Array.isArray(item.tiers) ? item.tiers : []).map(function (tier) { return tier && tier.additionalInfo; }));
    var named = new Set();
    var reviewedOverride = false;
    var unreviewedPaymentProse = false;
    texts.forEach(function (value) {
      if (typeof value !== 'string') return;
      var confirmed = confirmedPayment(value, item, appType, frequency);
      if (confirmed) {
        named.add(confirmed);
        return;
      }
      var text = lower(value);
      var exactDisclosure = {
        '12 months - interest paid fortnightly (every 14 days)': 'fortnightly',
        'interest paid - fortnightly or monthly as nominated and balance on maturity': 'fortnightly_or_monthly',
      }[text];
      if (exactDisclosure) {
        named.add(exactDisclosure);
        return;
      }
      var match = /^(?:[\w -]+,\s*(?:,\s*)?|\d+ months? td )?interest (?:paid )?(fortnightly|every 14 days|four weekly|four-weekly|every 28 days|monthly|quarterly|annually|half yearly|half-yearly|semi-annually|6 monthly|at maturity|on maturity)\.?$/.exec(paymentTextForTerm(value, item.additionalValue));
      if (/^(?:12 months?,\s*)?interest paid monthly\.?$/.test(text) && frequency === 'P6M' &&
          Number(termMonths) === 12 && (appType === 'maturity' || appType === 'periodic')) {
        named.add('monthly');
        reviewedOverride = true;
      } else if (match) named.add(labels[match[1]]);
      else if (/\b(?:interest\b.*\b(?:paid|payment|maturity|fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually)|(?:paid|payable)\s+(?:fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually|at maturity))\b/.test(text)) {
        unreviewedPaymentProse = true;
      }
    });
    var disclosure = productPaymentDisclosure(productDescription, appType, cadence, termMonths, item.additionalValue);
    if (disclosure) named.add(disclosure);
    if (unreviewedPaymentProse || named.size > 1) return 'unknown';
    var label = named.values().next().value;
    if (reviewedOverride) return label || 'unknown';
    if (label === 'fortnightly_or_monthly') return appType === 'periodic' && (cadence === 'fortnightly' || cadence === 'monthly') ? label : 'unknown';
    if (appType === 'maturity' || appType === 'at_maturity') {
      if (label && label !== 'at_maturity') return label === cadence ? label : 'unknown';
      var order = durationOrder(frequency, item.additionalValue);
      return order !== null && order < 0 ? 'unknown' : 'at_maturity';
    }
    if (label) {
      if (appType === 'periodic' && cadence && label !== cadence &&
          (label !== 'at_maturity' || !termMonths || parseTermMonths(frequency) !== termMonths)) return 'unknown';
      return label;
    }
    if (appType === 'periodic' && !cadence && durationOrder(frequency, item.additionalValue) === 0) return 'at_maturity';
    return cadence || 'unknown';
  }

  function mortgageRibbonRow(rateRow, item) {
    var structuredPurpose = lower([rateRow.loan_purpose, item.loanPurpose].filter(Boolean).join(' '));
    var securityPurpose = structuredPurpose.includes('invest') ? 'investment' : 'owner_occupied';
    var repaymentHints = [rateRow.repayment_type, item.repaymentType].filter(Boolean).join(' ');
    var repaymentType = normalizeRepaymentType(repaymentHints);
    var lendingRateType = String(item.lendingRateType || rateRow.rate_type || '').trim();
    var contextParts = [item.additionalInfo, item.additionalValue, item.name];
    var contextText = contextParts.filter(Boolean).join(' | ');
    var rateStructureText = [lendingRateType, item.name || '', rateRow.term || '', contextText].filter(Boolean).join(' ');
    var fullContext = [contextText, rateRow.product_name].join(' ');
    var productLvr = Array.isArray(item.productLvrConstraints) ? item.productLvrConstraints : [];
    var lvrResolved = resolveLvrTier(fullContext, item, productLvr);
    var lvrTier = lvrResolved.tier;
    var featureSet = normalizeFeatureSet(fullContext, null);
    var rateStructureGroup = rateStructureGroupFromText(rateStructureText);
    return {
      bank_name: String(rateRow.provider || '').trim(),
      security_purpose: securityPurpose,
      repayment_type: repaymentType,
      rate_structure: rateStructureGroup,
      ribbon_fixed_term:
        rateStructureGroup === 'fixed' ? fixedTermYearsFromText(rateStructureText) : '',
      lvr_tier: lvrTier,
      lvr_source: lvrResolved.source,
      feature_set: featureSet,
      product_name: trimProduct(rateRow.product_name),
      product_id: String(rateRow.product_id || ''),
    };
  }

  function savingsRibbonRow(rateRow, item) {
    var productHint = [rateRow.product_name, rateRow.category].join(' ');
    var accountType = normalizeAccountType(productHint);
    var rateType = normalizeDepositRateType(item.depositRateType || item.rateType || item.type || rateRow.rate_type);
    var bounds = parseTierBounds(item);
    var featureSet = normalizeFeatureSet(productHint + ' ' + String(item.additionalInfo || ''), null);
    return {
      bank_name: String(rateRow.provider || '').trim(),
      account_type: accountType,
      rate_type: rateType,
      min_balance: bounds.min,
      max_balance: bounds.max,
      feature_set: featureSet,
      product_name: trimProduct(rateRow.product_name),
      product_id: String(rateRow.product_id || ''),
    };
  }

  function tdRibbonRow(rateRow, item) {
    item = Object.assign({
      applicationType: rateRow.application_type, applicationFrequency: rateRow.application_frequency,
      additionalValue: rateRow.term,
    }, item);
    var termMonths =
      parseTermMonths(item.additionalValue || '') ||
      parseTermMonths(rateRow.term || '') ||
      parseTermMonths(item.name || '') ||
      parseTermMonths(rateRow.product_name || '');
    if (termMonths == null || !Number.isFinite(termMonths) || termMonths < 1) termMonths = null;

    var bounds = parseTierBounds(item);
    var paymentText = [item.applicationFrequency, item.additionalInfo, item.applicationType].join(' ');
    var interestPayment = rateRow.legacy_source_payment || normalizeInterestPayment(item, termMonths, rateRow.description);
    var depositRateType = String(item.depositRateType || item.rateType || rateRow.rate_type || '').trim();
    var rateStructureText = [depositRateType, item.name || ''].filter(Boolean).join(' ');
    var depositKind = normalizeDepositRateType(depositRateType);
    var featureSet = normalizeFeatureSet([rateRow.product_name, paymentText].join(' '), null);

    return {
      bank_name: String(rateRow.provider || '').trim(),
      term_months: termMonths,
      min_balance: bounds.min,
      max_balance: bounds.max,
      interest_payment: interestPayment,
      rate_structure: tdRateStructureGroupFromText(rateStructureText, depositKind),
      feature_set: featureSet,
      product_name: trimProduct(rateRow.product_name),
      product_id: String(rateRow.product_id || ''),
    };
  }

  function parseBalance(value) {
    if (value === undefined || value === null || value === '') return null;
    var n = Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function isRibbonNormalized(rateRow) {
    return rateRow.ribbon_normalized === true || rateRow.ribbon_normalized === '1';
  }

  function normalizedRateStructureGroup(structureRaw) {
    var g = String(structureRaw || '').trim().toLowerCase();
    if (g === 'fixed' || g === 'variable') return g;
    return rateStructureGroupFromText(structureRaw);
  }

  function ribbonRowFromFlat(rateRow, section) {
    var bMin = parseBalance(rateRow.balance_min);
    var bMax = parseBalance(rateRow.balance_max);
    var bank = String(rateRow.provider || '').trim();
    if (section === 'Mortgage') {
      var structureRaw = rateRow.ribbon_rate_structure;
      var structureGroup = normalizedRateStructureGroup(structureRaw);
      return {
        bank_name: bank,
        security_purpose: rateRow.security_purpose,
        repayment_type: rateRow.ribbon_repayment_type,
        rate_structure: structureGroup,
        ribbon_fixed_term: String(rateRow.ribbon_fixed_term || '').trim(),
        lvr_tier: rateRow.lvr_tier,
        lvr_source: rateRow.lvr_source,
        feature_set: rateRow.feature_set,
        product_name: trimProduct(rateRow.product_name),
        product_id: String(rateRow.product_id || ''),
      };
    }
    if (section === 'Savings') {
      return {
        bank_name: bank,
        account_type: rateRow.account_type,
        rate_type: rateRow.ribbon_deposit_kind,
        min_balance: bMin,
        max_balance: bMax,
        feature_set: rateRow.feature_set,
        product_name: trimProduct(rateRow.product_name),
        product_id: String(rateRow.product_id || ''),
      };
    }
    var tm = Number(rateRow.term_months);
    if (!Number.isFinite(tm) || tm < 1) tm = null;
    return {
      bank_name: bank,
      term_months: tm,
      min_balance: bMin,
      max_balance: bMax,
      interest_payment: rateRow.interest_payment,
      rate_structure: tdRateStructureGroupFromText(
        rateRow.ribbon_rate_structure,
        rateRow.ribbon_deposit_kind,
      ),
      feature_set: rateRow.feature_set,
      product_name: trimProduct(rateRow.product_name),
      product_id: String(rateRow.product_id || ''),
    };
  }

  function sectionSlug(section) {
    if (section === 'Savings') return 'savings';
    if (section === 'TD') return 'term-deposits';
    return 'home-loans';
  }

  /** Align section-row ribbon facets with history (cdr_dashboard_server.canonicalize_history_row). */
  function hydrateCanonicalRibbonFields(rateRow, section) {
    if (!rateRow || !section) return;
    var structureRaw = rateRow.ribbon_rate_structure;
    if (section === 'Mortgage') {
      var group = rateStructureGroupFromText(structureRaw);
      rateRow.ribbon_rate_structure = group || '';
      if (group === 'fixed' && !String(rateRow.ribbon_fixed_term || '').trim()) {
        var years = fixedTermYearsFromText(structureRaw);
        if (years) rateRow.ribbon_fixed_term = years;
      }
      return;
    }
    if (section === 'Savings' || section === 'TD') {
      rateRow.ribbon_rate_structure = tdRateStructureGroupFromText(structureRaw, rateRow.ribbon_deposit_kind);
    }
  }

  function productKeyFromRate(rateRow) {
    return (
      String(rateRow.product_key || '') +
      '\u0001' +
      String(rateRow.rate_family || '') +
      '\u0001' +
      String(rateRow.rate_index || '') +
      '\u0001' +
      String(rateRow.rate_type || '') +
      '\u0001' +
      String(rateRow.term || '')
    );
  }

  /**
   * @param {object[]} rateRows normalized visible rows (post LocalCdrUtils.normalizeRows)
   * @param {string} section Mortgage | Savings | TD
   */
  function toRibbonProducts(rateRows, section) {
    var out = [];
    for (var i = 0; i < rateRows.length; i += 1) {
      var rateRow = rateRows[i];
      var item = parseJson(rateRow.details_json, {});
      var ribbonRow = isRibbonNormalized(rateRow)
        ? ribbonRowFromFlat(rateRow, section)
        : section === 'Mortgage'
          ? mortgageRibbonRow(rateRow, item)
          : section === 'Savings'
            ? savingsRibbonRow(rateRow, item)
            : tdRibbonRow(rateRow, item);
      out.push({
        row: ribbonRow,
        key: productKeyFromRate(rateRow),
        __cdrRate: rateRow,
      });
    }
    return out;
  }

  window.LocalCdrRibbonMap = {
    sectionSlug: sectionSlug,
    hydrateCanonicalRibbonFields: hydrateCanonicalRibbonFields,
    toRibbonProducts: toRibbonProducts,
  };
})();
