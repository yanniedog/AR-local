(function (root) {
  'use strict';
  const FORMAT = 'ar-dashboard-history-dictionary-v1';
  const GROUPED_FORMAT = 'ar-dashboard-history-grouped-v2';
  const MAX_ROWS = 2000000;
  const variableFields = ['run_date', 'carry_forward'];
  const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
  function invalid() { throw new Error('Invalid or oversized dashboard history transport'); }
  function object(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }
  function decode(payload, expectedSection) {
    if (!object(payload) || own(payload, 'rates')) invalid();
    const grouped = payload.format === GROUPED_FORMAT;
    if ((!grouped && payload.format !== FORMAT)
        || own(payload, grouped ? 'observations' : 'observation_groups')) invalid();
    if (!['Mortgage', 'Savings', 'TD'].includes(payload.section)
        || expectedSection !== undefined && payload.section !== expectedSection) invalid();
    const dates = payload.run_dates;
    if (!Array.isArray(dates) || dates.some((day, index) => typeof day !== 'string'
        || !/^\d{4}-\d{2}-\d{2}$/.test(day) || !Number.isFinite(Date.parse(day))
        || new Date(day).toISOString().slice(0,10) !== day || index > 0 && day <= dates[index-1])) invalid();
    const knownDates = new Set(dates);
    if (!Number.isSafeInteger(payload.carry_forward_count) || payload.carry_forward_count < 0) invalid();
    const { columns, values, templates, row_count: count } = payload;
    if (Number.isSafeInteger(count) && count > MAX_ROWS) {
      throw new Error('Invalid or oversized dashboard history transport (row limit exceeded)');
    }
    const observations = grouped ? payload.observation_groups : payload.observations;
    if (!Array.isArray(columns) || columns.length > 64 || new Set(columns).size !== columns.length
        || columns.some(key => typeof key !== 'string' || !key.length || key.length > 128 || variableFields.includes(key))) invalid();
    if (!Array.isArray(values) || values.length > 300000 || values.some(value =>
      value !== null && !['string', 'boolean', 'number'].includes(typeof value)
      || typeof value === 'number' && !Number.isFinite(value))) invalid();
    if (!Array.isArray(templates) || templates.length > 100000 || !Array.isArray(observations)
        || !Number.isSafeInteger(count) || count < observations.length) invalid();
    const validIndex = index => Number.isSafeInteger(index) && index >= -1 && index < values.length;
    const decodedTemplates = templates.map(template => {
      if (!Array.isArray(template) || template.length !== columns.length || !template.every(validIndex)) invalid();
      return Object.fromEntries(columns.flatMap((key, index) => template[index] === -1 ? [] : [[key, values[template[index]]]]));
    });
    let carried = 0;
    const rates = [];
    function append(template, day, carry) {
      if (!Number.isSafeInteger(template) || template < 0 || template >= decodedTemplates.length
          || !validIndex(day) || !validIndex(carry) || day === -1 || !knownDates.has(values[day])) invalid();
      const row = { ...decodedTemplates[template], run_date: values[day] };
      if (carry !== -1) row.carry_forward = values[carry];
      if (row.carry_forward === '1') carried += 1;
      rates.push(row);
    }
    for (const observation of observations) {
      if (!Array.isArray(observation) || observation.length !== 3) invalid();
      if (!grouped) {
        append(...observation);
        continue;
      }
      const [day, carry, ids] = observation;
      if (!Array.isArray(ids) || !ids.length || ids.length > count - rates.length) invalid();
      for (const template of ids) append(template, day, carry);
    }
    if (rates.length !== count || carried !== payload.carry_forward_count) invalid();
    const metadata = Object.fromEntries(Object.entries(payload).filter(([key]) =>
      !['format', 'columns', 'values', 'templates', 'observations', 'observation_groups', 'row_count'].includes(key)));
    return { ...metadata, rates };
  }
  const api = { decode };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.LocalCdrHistoryTransport = api;
})(typeof window === 'object' ? window : globalThis);
