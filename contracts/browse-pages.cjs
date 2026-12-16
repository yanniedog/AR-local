modules["./registeredLenderHosts"] = {};
((exports, require) => {
"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.isLenderHost = isLenderHost;
const LENDER_HOSTS = new Set([
    '360mms.com.au',
    'aaafin.com.au',
    'abacushomeloans.com.au',
    'afghomeloans.com.au',
    'alex.bank',
    'allstatehomeloans.com.au',
    'amanah.com.au',
    'amo.com.au',
    'amp.com.au',
    'anz.com',
    'anz.com.au',
    'arabbank.com.au',
    'aussie.com.au',
    'australianfinancialholdings.com',
    'australianmilitarybank.com.au',
    'australianmutual.bank',
    'auswidebank.com.au',
    'axislending.com.au',
    'bankaust.com.au',
    'bankfirst.com.au',
    'bankofchina.com',
    'bankofmelbourne.com.au',
    'bankofus.com.au',
    'bankorange.com.au',
    'banksa.com.au',
    'banksyd.com.au',
    'bankvic.com.au',
    'bankwaw.com.au',
    'bankwest.com.au',
    'bcu.com.au',
    'bendigobank.com.au',
    'bettermm.com.au',
    'beyondbank.com.au',
    'bluebayhomeloans.com.au',
    'bnk.com.au',
    'boq.com.au',
    'boqspecialist.com.au',
    'borderbank.com.au',
    'brokenhill.bank',
    'business.hsbc.com.au',
    'cairnsbank.com.au',
    'capricornian.com.au',
    'centralmurray.bank',
    'coastline.com.au',
    'colcap.com.au',
    'coles.com.au',
    'collectivelending.com.au',
    'commbank.com.au',
    'communityfirst.com.au',
    'connectivehomeloans.com.au',
    'creditunionsa.com.au',
    'crownmoneymanagement.com.au',
    'cschl.com.au',
    'cwcu.com.au',
    'ddbank.com.au',
    'ddhgraham.com.au',
    'defencebank.com.au',
    'directcredit.com.au',
    'dnister.com.au',
    'easystreet.com.au',
    'empowermoney.com.au',
    'excelfundinggroup.com.au',
    'finstreet.au',
    'firstoptionbank.com.au',
    'fmbank.com.au',
    'folio.com.au',
    'freedomlend.com.au',
    'fscu.com.au',
    'futureassist.com.au',
    'gatewaybank.com.au',
    'geelongbank.com.au',
    'gmcu.com.au',
    'granitehomeloans.com.au',
    'greater.com.au',
    'greatsouthernbank.com.au',
    'greenhouse.net.au',
    'greenlinehomeloans.com.au',
    'heartlandbank.com.au',
    'hejazfs.com.au',
    'hino.com.au',
    'homeloans.com.au',
    'homestarfinance.com.au',
    'horizonbank.com.au',
    'hpbank.com.au',
    'hsbc.com.au',
    'humebank.com.au',
    'imb.com.au',
    'infinitygroupaustralia.com.au',
    'ing.com.au',
    'judo.bank',
    'koganmoney.com.au',
    'lcu.com.au',
    'lexus.com.au',
    'liberty.com.au',
    'lmglending.com.au',
    'macquarie.com.au',
    'mazda.com.au',
    'mebank.com.au',
    'meezanfinance.com.au',
    'mezy.com.au',
    'moneyplace.com.au',
    'mortgage-mart.com.au',
    'mortgagedirect.com.au',
    'mortgageway.com.au',
    'move.bank',
    'mycard.com.au',
    'myob.com',
    'mystate.com.au',
    'nab.com.au',
    'newcastlepermanent.com.au',
    'nicu.com.au',
    'nieuvision.com.au',
    'nrma.com.au',
    'originmms.com.au',
    'ownhome.com',
    'oxygen.com.au',
    'paypal.com',
    'pcapfinance.com.au',
    'peoplefirstbank.com.au',
    'pnbank.com.au',
    'policebank.com.au',
    'policecu.com.au',
    'poweralliancefinance.com.au',
    'powertorquefinance.com.au',
    'primemortgage.com.au',
    'qantasmoney.com',
    'qbank.com.au',
    'qudosbank.com.au',
    'queenslandcountry.bank',
    'rabobank.com.au',
    'ratemoney.com.au',
    'reduceloans.com.au',
    'regionalaustraliabank.com.au',
    'resimac.com.au',
    'resimacassetfinance.com.au',
    'revolut.com',
    'rhgmortgages.com.au',
    'riyadhfs.com.au',
    'rslmoney.com.au',
    'sccu.com.au',
    'scenefin.au',
    'somoney.com.au',
    'statecustodians.com.au',
    'stgeorge.com.au',
    'summerland.com.au',
    'suncorpbank.com.au',
    'suzuki.com.au',
    'swsbank.com.au',
    'synergyhomeloans.com.au',
    'themaccu.com.au',
    'themutual.com.au',
    'thriday.com.au',
    'tiimely.com',
    'tmbank.com.au',
    'toyota.com.au',
    'tradiesfinance.com.au',
    'transportmutual.com.au',
    'tshlc.com.au',
    'tyro.com',
    'ubank.com.au',
    'unibank.com.au',
    'unity.bank',
    'unloan.com.au',
    'up.com.au',
    'virginmoney.com.au',
    'westpac.com.au',
    'wholesalefunding.com.au',
    'wlth.com',
    'woolworthsteambank.com.au',
    'xinfinancial.com.au',
    'yard.com.au',
    'yourmanager.com.au',
    'zankfinancial.com.au',
    'www.abacushomeloans.com.au',
    'www.afghomeloans.com.au',
    'www.alex.bank',
    'www.amp.com.au',
    'www.anz.com',
    'www.anz.com.au',
    'www.arabbank.com.au',
    'www.aussie.com.au',
    'www.australianmilitarybank.com.au',
    'www.australianmutual.bank',
    'www.auswidebank.com.au',
    'www.bankaust.com.au',
    'www.bankfirst.com.au',
    'www.bankofchina.com',
    'www.bankofmelbourne.com.au',
    'www.bankorange.com.au',
    'www.banksa.com.au',
    'www.banksyd.com.au',
    'www.bankvic.com.au',
    'www.bankwest.com.au',
    'www.bcu.com.au',
    'www.bendigobank.com.au',
    'www.beyondbank.com.au',
    'www.bluebayhomeloans.com.au',
    'www.boq.com.au',
    'www.boqspecialist.com.au',
    'www.borderbank.com.au',
    'www.business.hsbc.com.au',
    'www.capricornian.com.au',
    'www.centralmurray.bank',
    'www.coastline.com.au',
    'www.coles.com.au',
    'www.commbank.com.au',
    'www.connectivehomeloans.com.au',
    'www.creditunionsa.com.au',
    'www.ddbank.com.au',
    'www.defencebank.com.au',
    'www.dnister.com.au',
    'www.fmbank.com.au',
    'www.fscu.com.au',
    'www.gatewaybank.com.au',
    'www.gmcu.com.au',
    'www.greater.com.au',
    'www.greatsouthernbank.com.au',
    'www.heartlandbank.com.au',
    'www.hino.com.au',
    'www.homeloans.com.au',
    'www.hpbank.com.au',
    'www.hsbc.com.au',
    'www.humebank.com.au',
    'www.imb.com.au',
    'www.ing.com.au',
    'www.judo.bank',
    'www.koganmoney.com.au',
    'www.lexus.com.au',
    'www.liberty.com.au',
    'www.macquarie.com.au',
    'www.mazda.com.au',
    'www.mebank.com.au',
    'www.mezy.com.au',
    'www.mortgagedirect.com.au',
    'www.mycard.com.au',
    'www.myob.com',
    'www.newcastlepermanent.com.au',
    'www.nicu.com.au',
    'www.nieuvision.com.au',
    'www.nrma.com.au',
    'www.originmms.com.au',
    'www.paypal.com',
    'www.peoplefirstbank.com.au',
    'www.pnbank.com.au',
    'www.policebank.com.au',
    'www.policecu.com.au',
    'www.poweralliancefinance.com.au',
    'www.powertorquefinance.com.au',
    'www.qantasmoney.com',
    'www.qudosbank.com.au',
    'www.queenslandcountry.bank',
    'www.rabobank.com.au',
    'www.reduceloans.com.au',
    'www.regionalaustraliabank.com.au',
    'www.resimac.com.au',
    'www.resimacassetfinance.com.au',
    'www.revolut.com',
    'www.rhgmortgages.com.au',
    'www.rslmoney.com.au',
    'www.sccu.com.au',
    'www.somoney.com.au',
    'www.statecustodians.com.au',
    'www.stgeorge.com.au',
    'www.suncorpbank.com.au',
    'www.suzuki.com.au',
    'www.swsbank.com.au',
    'www.themutual.com.au',
    'www.thriday.com.au',
    'www.tmbank.com.au',
    'www.toyota.com.au',
    'www.transportmutual.com.au',
    'www.tyro.com',
    'www.ubank.com.au',
    'www.unibank.com.au',
    'www.unity.bank',
    'www.unloan.com.au',
    'www.westpac.com.au',
    'www.xinfinancial.com.au',
    'alex.com.au',
    'athena.com.au',
    'betterchoice.com.au',
    'bhccu.com.au',
    'bluestone.com.au',
    'cmcu.com.au',
    'commsec.com.au',
    'connectivelending.com.au',
    'gcmutual.bank',
    'goldfieldsmoney.com.au',
    'heritage.com.au',
    'latrobefinancial.com.au',
    'loans.com.au',
    'mamoney.com.au',
    'mortgagechoice.com.au',
    'orangecu.com.au',
    'orde.com.au',
    'peppermoney.com.au',
    'plenti.com.au',
    'racq.com',
    'swscu.com.au',
    'tcu.com.au',
    'thinktank.au',
    'tiimelyhome.com.au',
    'unbankcompany.com',
    'unloan.com',
    'wawcu.com.au',
    'wise.com',
    'www.cwcu.com.au',
    'www.mortgage-mart.com.au',
    'www.nab.com.au',
    'www.orde.com.au',
    'www.qbank.com.au',
    'www.racq.com',
    'www.summerland.com.au',
    'www.themaccu.com.au',
]);
function isLenderHost(host) {
    return LENDER_HOSTS.has(host);
}
})(modules["./registeredLenderHosts"], id => modules[id.replace("../data/", "./")]);
modules["./trustedExternalUrl"] = {};
((exports, require) => {
"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.trustedExternalUrl = trustedExternalUrl;
const registeredLenderHosts_1 = require("./registeredLenderHosts");
const standardUrl_1 = require("./standardUrl");
const MAX_EXTERNAL_URL_LENGTH = 2_048;
const LENDER_DOCUMENT_PATHS = {
    'assets.ctfassets.net': /^\/nbklqgdg5mdx\/[A-Za-z0-9]+\/[a-f0-9]{32}\/[^/]+\.pdf$/i,
    'assets.redzed.com': /^\/download\/[a-f0-9]{32}$/,
    'iezukf.files.cmp.optimizely.com': /^\/download\/f35d9a70851911efaaa8368884597301$/,
    'd9a7lp1kie9ya.cloudfront.net': /^\/\d{4}\/\d{2}\/[^/]+\.pdf$/i,
    'cdn.bfldr.com': /^\/1R31Y8GR\/as\//,
    'cdn.intelligencebank.com': /^\/au\/share\/(?:e3Gq6M|NZw2|w8gXkZ)\//,
    'cdn.mediavalet.com': /^\/aunsw\/policebank\//,
    'cdn.gsb1.prod.cxnpl.io': /^\/files\/(?:products\/|app\/Terms%20and%20Conditions\.pdf$)/,
    'cdn.moby-prod.prod.cxnpl.io': /^\/files\/products\//,
    'cdn.troy-prod.troy-prod.cxnpl.io': /^\/files\/products\//,
    'brokenhill.apply-online.com.au': /^\/$/,
    'nationalseniors.com.au': /^\/(?:moneymanager|services\/financial\/termdeposit)\/?$/,
    'nt.gov.au': /^\/property\/home-owner-assistance\/low-deposit-home-loans\/?$/,
    'www.agriculture.gov.au': /^\/ag-farm-food\/drought\/assistance\/fmd\/?$/,
    'www.apra.gov.au': /^\/financial-claims-scheme(?:-0)?\/?$/,
    'www.housingaustralia.gov.au': /^\/support-buy-home\/eligibility-tool\/?$/,
};
const CREDENTIAL_QUERY_KEYS = new Set([
    'accesstoken',
    'apikey',
    'auth',
    'authorization',
    'key',
    'password',
    'passwd',
    'secret',
    'session',
    'sessionid',
    'signature',
    'token',
]);
function isHostOrSubdomain(host, approved) {
    return host === approved || host.endsWith(`.${approved}`);
}
function isPublicDnsHostname(host) {
    if (!host.includes('.') ||
        host.length > 253 ||
        host.includes(':') ||
        /^\d+(?:\.\d+){3}$/.test(host) ||
        host === 'localhost' ||
        host.endsWith('.localhost') ||
        host.endsWith('.local') ||
        host.endsWith('.internal') ||
        host.endsWith('.lan') ||
        host.split('.').some((label) => !label || label.length > 63 || label.startsWith('xn--'))) {
        return false;
    }
    return host
        .split('.')
        .every((label) => /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label));
}
function purposeAllowsUrl(parsed, purpose) {
    const host = parsed.hostname.toLowerCase();
    if (purpose === 'app_release') {
        return (host === 'github.com' &&
            /^\/yanniedog\/AR-app\/releases\/(?:tag|download)\/[^/]+(?:\/[^/]+)?\/?$/.test(parsed.pathname));
    }
    if (purpose === 'official_economic_source') {
        return isHostOrSubdomain(host, 'rba.gov.au') || isHostOrSubdomain(host, 'abs.gov.au');
    }
    if (purpose === 'official_market_source') {
        return (host === 'www.asx.com.au' || host === 'asx.com.au')
            && /^\/markets\/trade-our-derivatives-market\/futures-market\/rba-rate-tracker\/?$/.test(parsed.pathname)
            && !parsed.search;
    }
    return (0, registeredLenderHosts_1.isLenderHost)(host) || LENDER_DOCUMENT_PATHS[host]?.test(parsed.pathname) === true;
}
function hasCredentialLikeQuery(parsed) {
    return [...parsed.searchParams.keys()].some((key) => CREDENTIAL_QUERY_KEYS.has(key.toLowerCase().replaceAll('-', '').replaceAll('_', '')));
}
function trustedExternalUrl(request) {
    if (typeof request.url !== 'string' ||
        !request.url.trim() ||
        request.url.length > MAX_EXTERNAL_URL_LENGTH) {
        return { ok: false, message: 'This destination is missing or invalid.' };
    }
    let parsed;
    try {
        parsed = new standardUrl_1.StandardUrl(request.url.trim());
    }
    catch {
        return { ok: false, message: 'This destination is not a valid web address.' };
    }
    if (request.purpose === 'lender_source') {
        const candidate = new standardUrl_1.StandardUrl(parsed.toString());
        candidate.hostname = candidate.hostname.replace(/\.$/, '');
        if (purposeAllowsUrl(candidate, request.purpose)) {
            parsed = candidate;
            if (parsed.protocol === 'http:' && !parsed.port)
                parsed.protocol = 'https:';
        }
    }
    const host = parsed.hostname.toLowerCase();
    if (parsed.protocol !== 'https:' ||
        parsed.username ||
        parsed.password ||
        parsed.port ||
        hasCredentialLikeQuery(parsed) ||
        !isPublicDnsHostname(host)) {
        return {
            ok: false,
            message: 'Only approved, credential-free HTTPS destinations can be opened.',
        };
    }
    if (!purposeAllowsUrl(parsed, request.purpose)) {
        return {
            ok: false,
            message: 'This website is not approved for this type of source.',
        };
    }
    parsed.hash = request.purpose === 'lender_source' && Number.isSafeInteger(request.page)
        && request.page > 0 && request.page <= 512 ? `page=${request.page}` : '';
    return {
        ok: true,
        url: parsed.toString(),
        host,
        label: request.label,
        purpose: request.purpose,
    };
}
})(modules["./trustedExternalUrl"], id => modules[id.replace("../data/", "./")]);
modules["./productPageUrl"] = {};
((exports, require) => {
"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.PRODUCT_WEB_KINDS = void 0;
exports.productPageUrl = productPageUrl;
exports.productRatePageUrl = productRatePageUrl;
exports.ratePageRowFilter = ratePageRowFilter;
const standardUrl_1 = require("./standardUrl");
const trustedExternalUrl_1 = require("./trustedExternalUrl");
const standardizedProductDetail_1 = require("../data/standardizedProductDetail");
exports.PRODUCT_WEB_KINDS = ['overview', 'fees', 'eligibility', 'terms', 'bundle'];
const NON_PAGE_URL = /\.(?:pdf|json|xml|ya?ml|csv|rss|atom|txt)\/?$|(?:^|\/)(?:feed|rss|atom)(?:\/|$)/i;
const LANDING_PATH = /^\/(?:index\.(?:html?|php)\/?|home\/?|(?:en|en-au)\/?)?$/i;
function productPageUrl(url, allowLanding) {
    const result = (0, trustedExternalUrl_1.trustedExternalUrl)({ url, purpose: 'lender_source', label: 'Product' });
    if (!result.ok)
        return null;
    let hostname, pathname;
    try {
        ({ hostname, pathname } = new standardUrl_1.StandardUrl(result.url));
        pathname = decodeURIComponent(pathname);
    }
    catch {
        return null;
    }
    if (NON_PAGE_URL.test(pathname) || /^(?:apis?|cdr|cds|open-?banking)[.-]/i.test(hostname)
        || /(?:^|\/)(?:apis?|cds-au|open-?banking)(?:\/|$)/i.test(pathname))
        return null;
    if (!allowLanding && LANDING_PATH.test(pathname))
        return null;
    return result.url;
}
function productRatePageUrl(links, sourceUrl) {
    const overview = links?.overview ? productPageUrl(links.overview, false) : null;
    if (overview)
        return overview;
    return sourceUrl ? productPageUrl(sourceUrl, true) : null;
}
function ratePageRowFilter(products, sourceUrl) {
    if (!products)
        return null;
    const known = new Map();
    const overviewPages = new Map();
    const sourcePages = new Map();
    const approved = (url, allowLanding) => {
        if (!url)
            return false;
        const pages = allowLanding ? sourcePages : overviewPages;
        const cached = pages.get(url);
        if (cached !== undefined)
            return cached;
        const valid = productPageUrl(url, allowLanding) !== null;
        pages.set(url, valid);
        return valid;
    };
    return row => {
        let linked = known.get(row.product_key);
        if (linked === undefined) {
            const detail = products[row.product_key];
            linked = approved(detail?.links?.overview, false);
            if (!linked) {
                const standardized = (0, standardizedProductDetail_1.getStandardizedDetail)(detail)?.links;
                linked = approved(standardized?.productPageUrl, true)
                    || approved(standardized?.overview, false)
                    || approved(sourceUrl?.(row.product_key), true);
            }
            known.set(row.product_key, linked);
        }
        return linked;
    };
}
})(modules["./productPageUrl"], id => modules[id.replace("../data/", "./")]);
const { isBroadlyAvailable } = modules["./rateClassification"];
const { ratePageRowFilter } = modules["./productPageUrl"];
function compileBrowse(core, details) {
  if (core.schema_version !== 1 || details.schema_version !== 1 || core.run_date !== details.run_date) return null;
  const positions = new Map(), allowed = new Set();
  for (const section of ['Mortgage', 'Savings', 'TD']) {
    const rows = core.sections[section]?.rates;
    if (!Array.isArray(rows)) return null;
    for (const row of rows) {
      if (section === 'Savings' && /^(?:fixed )?term deposit(?:\b|$)/i.test(String(row.product_name || '').trim().replace(/\s+/g, ' '))) return null;
      const key = row.product_key;
      if (typeof key !== 'string' || !key || !Object.hasOwn(details.products, key) || !details.products[key]) return null;
      if (!positions.has(key)) positions.set(key, positions.size);
      if (positions.size > 16384) return null;
      // eslint-disable-next-line no-undef
      if (!allowed.has(key) && isBroadlyAvailable(row, details.products[key])) allowed.add(key);
    }
  }
  if (!positions.size) return null;
  // Page membership is distinct from product eligibility. A projected
  // decision can filter a list, never supply a URL to the device.
  // eslint-disable-next-line no-undef
  const linked = ratePageRowFilter(details.products);
  function encode(matches) {
    const bytes = new Uint8Array(Math.ceil(positions.size / 8));
    for (const [key, index] of positions) {
      if (matches(key)) bytes[index >> 3] |= 1 << (index & 7);
    }
    return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  }
  return { count: positions.size, bits: encode(key => allowed.has(key)),
    page_bits: encode(key => linked({ product_key: key })) };
}
module.exports = compileBrowse;
