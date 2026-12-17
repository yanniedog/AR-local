(function (root) {
  'use strict';

  /** Term-deposit duration and interest-payment classification for the local ribbon map. */

  function lower(value) {
    return String(value == null ? '' : value).trim().toLowerCase();
  }

  function collapseWs(value) {
    return String(value == null ? '' : value).toLowerCase().split(/\s+/).filter(Boolean).join(' ');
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

  var deferredInterest = 'where terms exceed 12 months, interest is capitalised annually. interest payable in respect of the last ' +
    '12 months or part thereof is added to the balance at maturity.';

  function paymentStatement(text, item) {
    var term = item.additionalValue;
    if (text === 'a term deposit that pays interest on maturity') return 'at_maturity';
    if (text === 'a term deposit that pays interest monthly') return 'monthly';
    // An annual rate basis says nothing about when interest is credited.
    if (text === tdRateBasis.trim()) {
      if (item.applicationType === 'MATURITY') return 'at_maturity';
      if (item.applicationType === 'PERIODIC' && typeof item.applicationFrequency === 'string') {
        return TD_PAYMENT_FREQUENCIES[item.applicationFrequency] || null;
      }
    }
    if (text === deferredInterest) {
      var order = durationOrder('P12M', term);
      if (order !== null && order >= 0 && item.applicationType === 'MATURITY') return 'at_maturity';
    }
    var daily = /^(?:minimum investment amount and account balance is \$1000\. )?interest is calculated on the daily closing balance of your account and paid (monthly|at the end of the term)\.$/.exec(text);
    if (daily && item.calculationFrequency === 'P1D') return daily[1] === 'monthly' ? 'monthly' : 'at_maturity';
    var fixed = /^([1-9][0-9]{0,3}) (day|month) fixed term deposit with interest paid (at maturity|monthly|annually)$/.exec(text);
    if (fixed && durationOrder('P' + fixed[1] + fixed[2][0].toUpperCase(), term) === 0) {
      return fixed[3] === 'at maturity' ? 'at_maturity' : fixed[3];
    }
    var suffix = /^interest paid (at maturity|annually)\s*-\s*([1-9][0-9]{0,3}) months?$/.exec(text);
    if (suffix && durationOrder('P' + suffix[2] + 'M', term) === 0) return suffix[1] === 'at maturity' ? 'at_maturity' : suffix[1];
    if (/^interest (?:is )?paid on maturity into a (?:beyond bank savings account of your choice|nominated account)\.$/.test(text)) {
      return 'at_maturity';
    }
    if (text === 'interest is paid 6 monthly into a nominated account.') return 'semi_annually';
    var option = /^([1-9][0-9]{0,3}) month term option - (annual|6 monthly) interest payment option\. (6|12) monthly interest is paid evenly (6|12) months and at maturity\.(?: rate is on per annum basis\.)?$/.exec(text);
    if (option && durationOrder('P' + option[1] + 'M', term) === 0) {
      var interval = option[2] === 'annual' ? '12' : '6';
      if (interval === option[3] && interval === option[4] && Number(interval) <= Number(option[1])) {
        return interval === '12' ? 'annually' : 'semi_annually';
      }
    }
    return null;
  }

  function corroboratedStatement(text, item, appType, frequency) {
    var term = item.additionalValue;
    if (typeof item.applicationType !== 'string' || typeof term !== 'string' || /[^\x00-\x7f]/.test(term)) return null;
    if (Object.prototype.hasOwnProperty.call(item, 'applicationFrequency') &&
        (typeof item.applicationFrequency !== 'string' || /[^\x00-\x7f]/.test(item.applicationFrequency))) return null;
    var label = paymentStatement(text, item);
    if (!label || !isoDurationParts(term) || (label !== 'at_maturity' && !periodFits(frequency, term))) return null;
    if (label === 'at_maturity') {
      if (appType === 'maturity' && !Object.prototype.hasOwnProperty.call(item, 'applicationFrequency')) return label;
      if (appType === 'maturity' && text === deferredInterest && durationOrder('P12M', frequency) === 0) return label;
      if ((appType === 'periodic' || appType === 'maturity') && durationOrder(frequency, term) === 0) return label;
      return null;
    }
    return appType === 'periodic' && TD_PAYMENT_FREQUENCIES[frequency] === label ? label : null;
  }

  function periodFits(frequency, term) {
    var order = durationOrder(frequency, term);
    if (order !== null) return order <= 0;
    var interval = isoDurationParts(frequency), duration = isoDurationParts(term);
    if (!interval || !duration) return false;
    if (interval.unit === 'day') return interval.count <= 28 * duration.count;
    var longest = { 1: 31, 3: 92, 6: 184, 12: 366 };
    return longest[interval.count] <= duration.count;
  }

  function confirmedPayment(value, item, appType, frequency) {
    var text = collapseWs(value);
    if (appType === 'periodic' && isoDurationParts(item.additionalValue) && !periodFits(frequency, item.additionalValue)) return null;
    var corroborated = corroboratedStatement(text, item, appType, frequency);
    if (corroborated) return corroborated;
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

  function paymentTextForTerm(value, duration) {
    var text = collapseWs(value);
    var offer = /^rate for a ([1-9][0-9]{0,3})(?: - ([1-9][0-9]{0,3}))? month term, (interest paid .+)$/.exec(text);
    if (offer && typeof duration === 'string') {
      var first = durationOrder('P' + offer[1] + 'M', duration);
      var last = durationOrder('P' + (offer[2] || offer[1]) + 'M', duration);
      if (first !== null && last !== null && first <= 0 && last >= 0) return offer[3];
    }
    var match = /^([0-9]{1,4}) (days?|months?)(?:,\s*(?:,\s*)?| td )(interest .+)$/.exec(text);
    if (match && typeof duration === 'string' && durationOrder('P' + match[1] + match[2][0].toUpperCase(), duration) === 0) {
      return match[3];
    }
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

  function productPaymentDisclosure(description, appType, cadence, termMonths, rateTerm) {
    if (appType !== 'maturity' && appType !== 'at_maturity') return null;
    if (collapseWs(description) === INCOME_PLUS_MONTHLY_DISCLOSURE && cadence === 'monthly') return 'monthly';
    if (collapseWs(description) === INVESTMENT_PLUS_DISCLOSURE && cadence === 'annually' &&
        Number.isInteger(termMonths) && termMonths > 12 && termMonths <= 36 &&
        lower(rateTerm) === 'p' + termMonths + 'm') return 'annually';
    return null;
  }

  function isoDurationParts(value) {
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

  function durationOrder(interval, term) {
    var a = isoDurationParts(interval), b = isoDurationParts(term);
    return a && b && a.unit === b.unit ? a.count - b.count : null;
  }

  function resolvedTermRef(item, termMonths) {
    var raw = item && item.additionalValue;
    if (isoDurationParts(raw)) return raw;
    if (Number.isFinite(termMonths) && termMonths === Math.floor(termMonths) && termMonths > 0 && termMonths <= 1200) {
      return 'P' + termMonths + 'M';
    }
    return raw;
  }

  function maturityFromInterval(frequency, termRef) {
    var order = durationOrder(frequency, termRef);
    if (order !== null) return order < 0 ? 'unknown' : 'at_maturity';
    if (isoDurationParts(frequency) && isoDurationParts(termRef)) return 'unknown';
    return 'at_maturity';
  }

  function normalizeInterestPayment(item, termMonths, productDescription) {
    var appType = lower(item.applicationType);
    var frequency = String(item.applicationFrequency || '').trim().toUpperCase().replace(/^P0+(?=[1-9]\d*[DMWY]$)/, 'P');
    var cadence = TD_PAYMENT_FREQUENCIES[frequency];
    var termRef = resolvedTermRef(item, termMonths);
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
      var text = collapseWs(value);
      var exactDisclosure = {
        '12 months - interest paid fortnightly (every 14 days)': 'fortnightly',
        'interest paid - fortnightly or monthly as nominated and balance on maturity': 'fortnightly_or_monthly',
      }[text];
      if (exactDisclosure) {
        named.add(exactDisclosure);
        return;
      }
      var prose = text.replace(/\b(?:fees?|charges?|amounts?|credits?|funds|principal) (?:(?:is|are|was|were|must be|will be) )?(?:paid|payable|credited)\b/g, '');
      var match = /^interest (?:paid )?(fortnightly|every 14 days|four weekly|four-weekly|every 28 days|monthly|quarterly|annually|half yearly|half-yearly|semi-annually|6 monthly|at maturity|on maturity)\.?$/.exec(paymentTextForTerm(value, item.additionalValue));
      if (match && (text === 'interest paid monthly' || text === '12 months, interest paid monthly') && frequency === 'P6M' &&
          Number(termMonths) === 12 && (appType === 'maturity' || appType === 'periodic')) {
        named.add('monthly');
        reviewedOverride = true;
      } else if (match) named.add(labels[match[1]]);
      else if (/\b(?:interest\b.*\b(?:paid|payment|maturity|fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually)|(?:paid|payable|credited))\b/.test(prose)) {
        unreviewedPaymentProse = true;
      }
    });
    var disclosure = productPaymentDisclosure(productDescription, appType, cadence, termMonths, item.additionalValue);
    if (disclosure) named.add(disclosure);
    if (unreviewedPaymentProse || named.size > 1) return 'unknown';
    var label = named.values().next().value;
    if (appType === 'periodic' && cadence && isoDurationParts(termRef) && !periodFits(frequency, termRef)) return 'unknown';
    if (reviewedOverride) return label || 'unknown';
    if (label === 'fortnightly_or_monthly') return appType === 'periodic' && (cadence === 'fortnightly' || cadence === 'monthly') ? label : 'unknown';
    if (appType === 'maturity' || appType === 'at_maturity') {
      if (label && label !== 'at_maturity') return label === cadence ? label : 'unknown';
      return maturityFromInterval(frequency, termRef);
    }
    if (label) {
      if (appType === 'periodic' && cadence && label !== cadence &&
          (label !== 'at_maturity' || !termMonths || parseTermMonths(frequency) !== termMonths)) return 'unknown';
      if (appType === 'periodic' && label === 'at_maturity') {
        var shorter = durationOrder(frequency, termRef);
        if (shorter !== null && shorter < 0) return 'unknown';
      }
      return label;
    }
    if (appType === 'periodic' && !cadence && durationOrder(frequency, termRef) === 0) return 'at_maturity';
    return cadence || 'unknown';
  }

  root.LocalCdrTdPayment = {
    parseTermMonths: parseTermMonths,
    normalizeInterestPayment: normalizeInterestPayment,
    PAYMENT_FREQUENCIES: TD_PAYMENT_FREQUENCIES,
  };
})(typeof window !== 'undefined' ? window : globalThis);
