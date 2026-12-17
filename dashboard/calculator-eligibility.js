(function (root, factory) {
  'use strict';
  const api = factory();
  root.AR = root.AR || {};
  root.AR.calculatorEligibility = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function isProjectionSafeMortgageRate(row) {
    const rateType = String((row && row.rate_type) || '').toUpperCase();
    return rateType !== 'DISCOUNT' && rateType !== 'INTRODUCTORY' && rateType !== 'INTRO';
  }

  function isProjectionSafeSavingsRate(row) {
    const kind = String((row && row.ribbon_deposit_kind) || '').toLowerCase();
    return kind !== 'introductory' && kind !== 'intro';
  }

  /** Keep the disclosed coefficient and decimal exponent, including sub-cent cutoffs. */
  function decimalAmount(value) {
    if (typeof value !== 'string' && typeof value !== 'number') return null;
    if (typeof value === 'number' && Math.abs(value) > Number.MAX_SAFE_INTEGER) return null;
    const raw = String(value).trim();
    if (raw.length > 260) return null;
    const match = /^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d{1,3}))?$/.exec(raw);
    if (!match || (!match[2] && !match[3])) return null;
    const fraction = match[3] || '';
    const power = Number(match[4] || 0) - fraction.length;
    if (Math.abs(power) > 260) return null;
    return { digits: BigInt(match[2] + fraction) * (match[1] === '-' ? -1n : 1n), power };
  }

  function difference(left, right) {
    const unit = Math.min(left.power, right.power);
    return left.digits * 10n ** BigInt(left.power - unit) - right.digits * 10n ** BigInt(right.power - unit);
  }

  /** Do not simulate a different amount if the numeric input would round. */
  function projectionBalance(raw) {
    if (raw === '') return 0;
    const exact = decimalAmount(raw);
    if (!exact || exact.digits < 0n) return NaN;
    const value = Number(raw);
    const projected = decimalAmount(value);
    return projected && difference(projected, exact) === 0n ? value : NaN;
  }

  function withinBalanceRange(row, amount) {
    const value = decimalAmount(amount);
    if (!value || value.digits < 0n) return false;
    for (const field of ['balance_min', 'balance_max']) {
      const raw = row[field];
      if (raw == null || raw === '') continue;
      const bound = decimalAmount(raw);
      if (!bound) return false;
      const delta = difference(value, bound);
      if (field === 'balance_min' ? delta < 0n : delta > 0n) return false;
    }
    return true;
  }

  /** Numeric eligibility follows docs/LVR_INTERVAL_CONTRACT.md; unknown fails closed. */
  function mortgageLvrEligible(row, value) {
    if (!Number.isFinite(value) || value <= 0 || value > 100) return false;
    const tier = String((row && row.lvr_tier) || '').trim().toLowerCase();
    let match = /^lvr_(=|<=|<)?(\d+(?:\.\d+)?)%$/.exec(tier);
    if (match) {
      const hi = Number(match[2]);
      return hi > 0 && hi <= 100 && (match[1] === '<' ? value < hi : value <= hi);
    }
    match = /^lvr_(>=|>)?(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)%$/.exec(tier);
    if (match) {
      const lo = Number(match[2]), hi = Number(match[3]);
      const inclusive = match[1] === '>=';
      return hi <= 100 && (lo < hi || (inclusive && lo === hi)) &&
        (inclusive ? value >= lo : value > lo) && value <= hi;
    }
    match = /^lvr_(>=|>)(\d+(?:\.\d+)?)%$/.exec(tier);
    if (!match) return false;
    const lo = Number(match[2]);
    return lo <= 100 && (match[1] === '>=' ? value >= lo : value > lo);
  }

  return { isProjectionSafeMortgageRate, isProjectionSafeSavingsRate, mortgageLvrEligible, projectionBalance, withinBalanceRange };
});
