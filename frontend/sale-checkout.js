(function (root) {
  "use strict";

  function createPendingKeyStore() {
    const pending = new Map();
    return {
      keyFor(payload) {
        const signature = JSON.stringify(payload);
        if (!pending.has(signature)) pending.set(signature, root.crypto.randomUUID());
        return pending.get(signature);
      },
      clear(payload) {
        pending.delete(JSON.stringify(payload));
      },
    };
  }

  function createAttemptStore(keys) {
    let attempt = null;
    return {
      begin(body, serialized, inputSignature) {
        if (attempt) return attempt;
        attempt = { body, key: keys.keyFor(body), serialized, inputSignature };
        return attempt;
      },
      current() { return attempt; },
      succeeded() {
        if (!attempt) return;
        keys.clear(attempt.body);
        attempt = null;
      },
      failed(status) {
        if (attempt && Number.isInteger(status) && status >= 400 && status < 500) {
          keys.clear(attempt.body);
          attempt = null;
          return true;
        }
        return false;
      },
      startOver() {
        if (attempt) keys.clear(attempt.body);
        attempt = null;
      },
    };
  }

  root.AxomSaleCheckout = { createPendingKeyStore, createAttemptStore };
})(window);
