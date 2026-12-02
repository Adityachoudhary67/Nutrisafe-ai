/* ==========================================================================
   NutriSafe AI — image preparation
   Decodes a photo, downscales it so its longest edge is at most 1600 px, and
   re-encodes it as a JPEG at quality 0.85 before it is uploaded. This keeps
   phone photos small enough to analyse without exhausting device memory.

   The pure dimension helper is exported for Node so it can be unit tested.
   ========================================================================== */

(function (global) {
  "use strict";

  var MAX_EDGE = 1600;
  var JPEG_QUALITY = 0.85;
  // Refuse absurd source files before asking the browser to decode them.
  var MAX_DECODE_BYTES = 25 * 1024 * 1024;

  function fitDimensions(width, height, maxEdge) {
    width = Number(width);
    height = Number(height);
    maxEdge = Number(maxEdge) || MAX_EDGE;
    if (!isFinite(width) || !isFinite(height) || width <= 0 || height <= 0) {
      return null;
    }
    var longest = Math.max(width, height);
    var scale = Math.min(1, maxEdge / longest);
    return {
      width: Math.max(1, Math.round(width * scale)),
      height: Math.max(1, Math.round(height * scale)),
      scaled: scale < 1
    };
  }

  function canvasToJpeg(canvas, quality) {
    return new Promise(function (resolve, reject) {
      if (!canvas || typeof canvas.toBlob !== "function") {
        reject(new Error("This browser cannot export the optimised image."));
        return;
      }
      canvas.toBlob(function (blob) {
        if (!blob) {
          reject(new Error("The optimised image could not be encoded."));
          return;
        }
        resolve(blob);
      }, "image/jpeg", quality);
    });
  }

  async function decodeImage(file) {
    if (typeof createImageBitmap !== "function") {
      throw new Error("This browser cannot decode the selected image.");
    }
    try {
      // Honour EXIF orientation when the browser supports it.
      return await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch (first) {
      // Older implementations reject the options bag; retry without it.
      return await createImageBitmap(file);
    }
  }

  async function prepareImage(file, options) {
    options = options || {};
    if (!file) {
      throw new Error("No image was selected.");
    }
    var decodeLimit = options.maxDecodeBytes || MAX_DECODE_BYTES;
    if (file.size > decodeLimit) {
      throw new Error("That image is too large to prepare safely. Choose a smaller photo.");
    }

    var bitmap = await decodeImage(file);
    try {
      var target = fitDimensions(bitmap.width, bitmap.height,
                                 options.maxEdge || MAX_EDGE);
      if (!target) {
        throw new Error("The selected image has invalid dimensions.");
      }

      var canvas = document.createElement("canvas");
      canvas.width = target.width;
      canvas.height = target.height;
      var context = canvas.getContext("2d");
      if (!context) {
        throw new Error("The optimised image could not be prepared.");
      }
      context.drawImage(bitmap, 0, 0, target.width, target.height);

      var blob = await canvasToJpeg(canvas, options.quality || JPEG_QUALITY);
      var baseName = (file.name || "photo").replace(/\.[^.]+$/, "") || "photo";
      try {
        return new File([blob], baseName + ".jpg", {
          type: "image/jpeg",
          lastModified: Date.now()
        });
      } catch (unsupported) {
        // Some WebViews lack the File constructor; a Blob uploads fine too.
        return blob;
      }
    } finally {
      if (bitmap && typeof bitmap.close === "function") {
        bitmap.close();
      }
    }
  }

  var api = {
    MAX_EDGE: MAX_EDGE,
    JPEG_QUALITY: JPEG_QUALITY,
    MAX_DECODE_BYTES: MAX_DECODE_BYTES,
    fitDimensions: fitDimensions,
    prepareImage: prepareImage
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    global.ImageUtils = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
