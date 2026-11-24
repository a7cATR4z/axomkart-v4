"use strict";

window.AxomBarcodeScan = {
  createEnterHandler({ lookupBarcode, addItem, showMessage }) {
    const inFlight = new Map();
    let addQueue = Promise.resolve();

    return async function handle({ key, value } = {}) {
      if (key !== "Enter") return { handled: false };
      const code = String(value == null ? "" : value).trim();
      if (!code) return { handled: false };
      if (inFlight.has(code)) return inFlight.get(code);

      let lookup;
      try {
        lookup = Promise.resolve(lookupBarcode(code));
      } catch (error) {
        lookup = Promise.reject(error);
      }

      const previousAdd = addQueue;
      const operation = (async () => {
        let result;
        let failure;
        try {
          result = await lookup;
        } catch (error) {
          failure = error;
        }

        await previousAdd;
        if (failure) {
          if (failure.status === 404) return { handled: false, outcome: "not-found" };
          showMessage((failure && failure.message) || "Barcode lookup failed. Please retry.");
          return { handled: true, outcome: "error" };
        }

        const item = result && result.item;
        if (!item || !item.active) {
          showMessage("This product is inactive and cannot be sold.");
          return { handled: true, outcome: "blocked" };
        }

        try {
          if (addItem(item) === false) return { handled: true, outcome: "blocked" };
          return { handled: true, outcome: "added" };
        } catch (error) {
          showMessage((error && error.message) || "Could not add this product. Please retry.");
          return { handled: true, outcome: "error" };
        }
      })();

      inFlight.set(code, operation);
      addQueue = operation.then(() => undefined, () => undefined);
      try {
        return await operation;
      } finally {
        if (inFlight.get(code) === operation) inFlight.delete(code);
      }
    };
  },
};
