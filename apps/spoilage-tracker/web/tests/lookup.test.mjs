import test from "node:test";
import assert from "node:assert/strict";

import {
  gtinValid, gtin14, toEnglishMeasures, normalizeBrand,
  resolvePresetCategory, inferCategory, lookupProduct,
} from "../src/lookup.js";

function jsonResponse(data, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => data,
  };
}

function stubFetch(handler) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    const text = String(url);
    calls.push(text);
    return handler(text, calls.length, opts);
  };
  return {
    calls,
    restore() { globalThis.fetch = original; },
  };
}

const offUrl = (host, code) => `https://${host}/api/v2/product/${code}.json`;

test("gtin check digit and gtin14 padding match the desktop app", () => {
  assert.equal(gtinValid("036000291452"), true);
  assert.equal(gtinValid("036000291453"), false);
  assert.equal(gtinValid("123"), false);
  assert.equal(gtin14("850077328084"), "00850077328084");
  assert.equal(gtin14("0850077328084"), "00850077328084");
  assert.equal(gtin14("00850077328084"), "00850077328084");
  assert.equal(gtin14(" 850077328084 "), "00850077328084");
  assert.equal(gtin14(""), "");
});

test("toEnglishMeasures converts metric sizes and servings like Python", () => {
  const cases = {
    "28 g": "1 oz",
    "368g": "13 oz",
    "226.8 g": "8 oz",
    "170 g / 6 Oz": "6 oz",
    "5 Oz / 140 g": "5 oz",
    "5 oz (142 g)": "5 oz",
    "7 oz (198 g)": "7 oz",
    "4.6oz (130g)": "4.6 oz",
    "7oz Bag": "7 oz Bag",
    "Case of 8 X 5.6 Oz": "Case of 8 X 5.6 oz",
    "8 Ounce": "8 oz",
    "12oz": "12 oz",
    "5oz.": "5 oz",
    "8.00 oz": "8 oz",
    "16.9 fl oz": "16.9 fl oz",
    "330 ml": "11.2 fl oz",
    "2 L": "67.6 fl oz",
    "2 L (67.6 fl oz)": "67.6 fl oz",
    "5XL": "5XL",
    "Pack of 1": "Pack of 1",
    "1 portion (30 g)": "1 portion (1.1 oz)",
    "8 chips (28 g)": "8 chips (1 oz)",
    "1 serving (28 g) - 10 chips": "1 serving (1 oz) - 10 chips",
    "1 ONZ (28 g)": "1 oz",
    "0.50 ONZ (14 g)": "0.5 oz",
    "1/2 oz (14 g)": "1/2 oz",
    "1 oz about (28 g)": "1 oz",
    "1oz (28g/about 8 chips)": "1 oz (about 8 chips)",
    "28 g (28 g)": "1 oz",
    "0.667 CUP | ABOUT (28 g)": "0.667 CUP | ABOUT (1 oz)",
    "1 bottle (3000 g)": "1 bottle (6.6 lb)",
  };
  for (const [src, expected] of Object.entries(cases)) {
    assert.equal(toEnglishMeasures(src), expected, src);
  }
  assert.equal(toEnglishMeasures("28", true), "1 oz");
  assert.equal(toEnglishMeasures("28.349523125", true), "1 oz");
  assert.equal(toEnglishMeasures("30", true), "1.1 oz");
  assert.equal(toEnglishMeasures("1", true), "1");
  assert.equal(toEnglishMeasures("28"), "28");
  for (const s of ["1 oz", "7.2 oz", "1 portion (1 oz)", "6.6 lb",
    "16.9 fl oz", "7 oz Bag", "Case of 8 X 5.6 oz",
    "0.667 CUP | ABOUT (1 oz)", "1 oz (about 8 chips)"]) {
    assert.equal(toEnglishMeasures(toEnglishMeasures(s)), s, s);
  }
});

test("normalizeBrand matches the Python capitalization/spacing rules", () => {
  const cases = {
    "KETTLE BRAND": "Kettle Brand",
    "BOULDER CANYON": "Boulder Canyon",
    "BOOM CHICKA POP": "Boom Chicka Pop",
    "HIPPEAS": "Hippeas",
    "EPIC": "Epic",
    "Late JULY": "Late July",
    "living intentions": "Living Intentions",
    "The good crisp company": "The Good Crisp Company",
    "The GOOD Crisp Company": "The Good Crisp Company",
    "UNIQUE SNACKS": "Unique Snacks",
    "NOBRAND": "Nobrand",
    "QUESt": "Quest",
    "bare": "Bare",
    "COCA-COLA SERVICES SA/NV": "Coca-Cola Services SA/NV",
    "  My Dad's Chips  ": "My Dad's Chips",
    "Popcorn  Indiana": "Popcorn Indiana",
    "My\u00a0Dad\u2019s Chips": "My Dad's Chips",
    "Barbara s": "Barbara's",
    "Mark\u2019s": "Mark's",
    "ANGIE'S ": "Angie's",
    "Party Of": "Party of",
    "OF The People": "Of the People",
    "": "",
  };
  for (const [src, expected] of Object.entries(cases)) {
    assert.equal(normalizeBrand(src), expected, src);
  }
  for (const s of ["LesserEvil", "PopCorners", "Mi Niña", "Zacks Mighty",
    "iPhone", "McDonald's", "Stacy's", "4505", "USA Snacks", "P&G",
    "Ben & Jerry's", "Snyder's of Hanover"]) {
    assert.equal(normalizeBrand(s), s, s);
  }
});

test("category inference parity with Python rulebook + preset resolution", () => {
  const cases = [
    ["", "Whole Milk 1 Gallon", "Lactaid", "Milk"],
    ["", "Greek Yogurt Plain", "Chobani", "Yogurt"],
    ["", "Large Eggs 12 Count", "Eggland's Best", "Other Dairy"],
    ["", "Cheddar Cheese Block", "Tillamook", "Cheese"],
    ["", "Orange Juice", "Tropicana", "Beverages"],
    ["", "Dr Pepper Soda", "", "Beverages"],
    ["", "Dark Roast Ground Coffee", "Folgers", "Coffee"],
    ["", "Iced Tea Lemon", "Lipton", "Tea"],
    ["", "All Purpose Flour", "King Arthur", "Baking Supplies"],
    ["", "Spaghetti", "Barilla", "Pasta & Noodles"],
    ["", "Tomato Ketchup", "Heinz", "Condiments"],
    ["", "BBQ Sauce Original", "Sweet Baby Ray's", "Sauces & Marinades"],
    ["", "Salsa Medium", "Tostitos", "Salsa"],
    ["", "Peanut Butter Creamy", "Jif", "Nut Butters"],
    ["", "White Bread", "Wonder", "Bakery & Bread"],
    ["", "Potato Chips Sea Salt", "Kettle", "Chips & Crisps"],
    ["", "Pretzel Crisps", "", "Popcorn, Puffs & Pretzels"],
    ["", "Frozen Blueberries", "", "Frozen Fruit"],
    ["", "Frozen Cheese Pizza", "DiGiorno", "Frozen Pizza"],
    ["", "Vanilla Ice Cream", "Ben & Jerry's", "Ice Cream & Frozen Desserts"],
    ["", "Paper Towels 6 Rolls", "Bounty", "Household Essentials"],
    ["", "Laundry Detergent", "Tide", "Laundry Care"],
    ["", "Vitamin D3 1000 IU", "Nature Made", "Health & Wellness"],
    ["", "Toothpaste Whitening", "Crest", "Personal Care"],
    ["", "Canned Tomatoes", "", "Canned Goods"],
    ["", "Holiday Cookies", "", "Cookies"],
    ["", "Cinnamon Rolls", "", "Bakery & Bread"],
  ];
  for (const [raw, title, brand, expected] of cases) {
    assert.equal(inferCategory(raw, title, brand), expected, title);
  }
  for (const [raw, expected] of Object.entries({
    "Corn chips": "Chips & Crisps",
    "Dairy Products > Cheese": "Cheese",
    "Food, Beverages & Tobacco > Food Items > Snack Foods > Popcorn":
      "Popcorn, Puffs & Pretzels",
    "Crackers (Appetizers)": "Crackers",
    "Chips & Crisps": "Chips & Crisps",
  })) {
    assert.equal(inferCategory(raw, "", ""), expected, raw);
  }
  assert.equal(inferCategory("", "Mystery", "Acme", "Frozen Chicken Nuggets"),
    "Frozen Appetizers & Snacks");
  assert.equal(inferCategory("", "Mystery", "My Dad's Chips"), "Chips & Crisps");
  assert.equal(inferCategory("", "Mystery Widget", "Acme"), "");
  assert.equal(inferCategory("Miscellaneous", "Widget", "Acme"), "");
  assert.equal(resolvePresetCategory("chips & crisps"), "Chips & Crisps");
  assert.equal(resolvePresetCategory("Snacks > Chips"), "");
  assert.equal(inferCategory("Snacks > Chips", "", ""), "Chips & Crisps");
});

test("lookupProduct maps an Open Food Facts response (first hit wins)", async () => {
  const stub = stubFetch((url) => {
    if (url.includes("world.openfoodfacts.org")) {
      return jsonResponse({
        status: 1,
        product: {
          product_name_en: "Potato Chips Sea Salt",
          brands: "KETTLE BRAND,Other Co",
          manufacturing_places: "USA",
          generic_name: "Crispy chips",
          categories: "Snacks > Chips",
          quantity: "368 g",
          serving_size: "28 g",
          serving_quantity: 28,
          image_front_url: "https://img.example/front.jpg",
          allergens: "milk",
          ingredients_text: "Potatoes, oil",
          nutriments: { energy_100g: 500 },
        },
      });
    }
    throw new Error(`unexpected host: ${url}`);
  });
  try {
    const res = await lookupProduct("036000291452");
    assert.equal(res.found, true);
    assert.equal(res.source, "openfoodfacts");
    assert.equal(res.had_error, false);
    assert.equal(res.info.title, "Potato Chips Sea Salt");
    assert.equal(res.info.brand, "Kettle Brand");
    assert.equal(res.info.vendor, "USA");
    assert.equal(res.info.description, "Crispy chips");
    assert.equal(res.info.size, "13 oz");
    assert.equal("serving_size" in res.info, false);
    assert.equal("lowest_price" in res.info, false);
    assert.equal("highest_price" in res.info, false);
    assert.equal(res.info.category, "Chips & Crisps");
    assert.equal(res.info.image_url, "https://img.example/front.jpg");
    assert.equal(res.info.allergens, "milk");
    assert.equal(res.info.ingredients, "Potatoes, oil");
    assert.deepEqual(JSON.parse(res.info.nutriments), { energy_100g: 500 });
    assert.equal("_raw_category" in res.info, false);
    assert.equal(stub.calls.length, 1);
    assert.match(stub.calls[0], /world\.openfoodfacts\.org/);
  } finally {
    stub.restore();
  }
});

test("lookupProduct falls through to Open Beauty Facts and stops on first hit", async () => {
  const stub = stubFetch((url) => {
    if (url.includes("world.openfoodfacts.org")) return jsonResponse({ status: 0 });
    if (url.includes("world.openbeautyfacts.org")) {
      return jsonResponse({
        status: 1,
        product: {
          product_name: "Vanishing Cream",
          brands: "nivea,Beiersdorf",
          categories: "Skin Care",
          quantity: "200 ml",
        },
      });
    }
    throw new Error(`unexpected host: ${url}`);
  });
  try {
    const res = await lookupProduct("4005808265901");
    assert.equal(res.found, true);
    assert.equal(res.source, "openbeautyfacts");
    assert.equal(res.had_error, false);
    assert.equal(res.info.title, "Vanishing Cream");
    assert.equal(res.info.brand, "Nivea");
    assert.equal(res.info.size, "6.8 fl oz");
    assert.equal(stub.calls.length, 2);
    assert.match(stub.calls[1], /openbeautyfacts\.org/);
  } finally {
    stub.restore();
  }
});

test("lookupProduct stops after two consecutive provider errors", async () => {
  const stub = stubFetch(() => { throw new Error("network down"); });
  try {
    const res = await lookupProduct("036000291452");
    assert.equal(res.found, false);
    assert.equal(res.had_error, true);
    assert.equal(res.source, "");
    assert.equal(stub.calls.length, 2);
    assert.match(stub.calls[0], /openfoodfacts/);
    assert.match(stub.calls[1], /openbeautyfacts/);
  } finally {
    stub.restore();
  }
});

test("lookupProduct reports had_error when an early provider errors then another hits", async () => {
  const stub = stubFetch((url) => {
    if (url.includes("world.openfoodfacts.org")) throw new Error("timeout");
    if (url.includes("world.openbeautyfacts.org")) {
      return jsonResponse({
        status: 1,
        product: { product_name: "Hand Soap", brands: "soft soap", quantity: "12 fl oz" },
      });
    }
    throw new Error(`unexpected host: ${url}`);
  });
  try {
    const res = await lookupProduct("036000291452");
    assert.equal(res.found, true);
    assert.equal(res.source, "openbeautyfacts");
    assert.equal(res.had_error, true);
    assert.equal(res.info.title, "Hand Soap");
    assert.equal(stub.calls.length, 2);
  } finally {
    stub.restore();
  }
});

test("lookupProduct maps UPCitemdb offers/images/category after Open*Facts 404s", async () => {
  const stub = stubFetch((url) => {
    if (/open(food|beauty|petfood|products)facts/.test(url)) return jsonResponse({}, 404);
    if (url.includes("api.upcitemdb.com")) {
      return jsonResponse({
        items: [{
          title: "Cola 12 fl oz",
          brand: "coca-cola",
          manufacturer: "Coca-Cola Company",
          description: "Classic cola",
          category: "Beverages",
          size: "12 fl oz",
          model: "MK-01",
          color: "Red",
          images: ["https://img.example/cola.jpg"],
          offers: [
            { price: 1.99, currency: "USD" },
            { price: 2.49, currency: "USD" },
          ],
        }],
      });
    }
    throw new Error(`unexpected host: ${url}`);
  });
  try {
    const res = await lookupProduct("049000042566");
    assert.equal(res.found, true);
    assert.equal(res.source, "upcitemdb");
    assert.equal(res.had_error, false);
    assert.equal(res.info.title, "Cola 12 fl oz");
    assert.equal(res.info.brand, "Coca-Cola");
    assert.equal(res.info.vendor, "Coca-Cola Company");
    assert.equal(res.info.size, "12 fl oz");
    assert.equal(res.info.category, "Beverages");
    assert.equal("lowest_price" in res.info, false);
    assert.equal("highest_price" in res.info, false);
    assert.equal("currency" in res.info, false);
    assert.equal("model" in res.info, false);
    assert.equal("color" in res.info, false);
    assert.equal(res.info.image_url, "https://img.example/cola.jpg");
    assert.equal(stub.calls.length, 5);
    assert.match(stub.calls[4], /upcitemdb\.com/);
  } finally {
    stub.restore();
  }
});

test("lookupProduct maps Open Library for ISBN-13 and gates non-ISBN codes", async () => {
  const stub = stubFetch((url) => {
    if (/open(food|beauty|petfood|products)facts/.test(url)) return jsonResponse({}, 404);
    if (url.includes("api.upcitemdb.com")) return jsonResponse({ items: [] });
    if (url.includes("openlibrary.org")) {
      return jsonResponse({
        title: "The Pragmatic Programmer",
        publishers: ["Addison-Wesley Professional"],
        covers: [12345],
        number_of_pages: 352,
      });
    }
    throw new Error(`unexpected host: ${url}`);
  });
  try {
    const res = await lookupProduct("9780132350884");
    assert.equal(res.found, true);
    assert.equal(res.source, "openlibrary");
    assert.equal(res.info.title, "The Pragmatic Programmer");
    assert.equal(res.info.brand, "Addison-Wesley Professional");
    assert.equal(res.info.size, "352 pages");
    assert.equal(res.info.category, "");
    assert.equal(res.info.image_url,
      "https://covers.openlibrary.org/b/id/12345-L.jpg");
    assert.equal(stub.calls.length, 6);
    assert.match(stub.calls[5], /openlibrary\.org\/isbn\/9780132350884\.json/);

    stub.calls.length = 0;
    const miss = await lookupProduct("012345678905");
    assert.equal(miss.found, false);
    assert.equal(miss.had_error, false);
    assert.equal(stub.calls.some((u) => u.includes("openlibrary.org")), false);
    assert.equal(stub.calls.length, 5);
  } finally {
    stub.restore();
  }
});
