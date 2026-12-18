const EMPTY = { type: "FeatureCollection", features: [] };

export function validLocation(location) {
  return (
    location &&
    typeof location.latitude === "number" &&
    Number.isFinite(location.latitude) &&
    Math.abs(location.latitude) <= 90 &&
    typeof location.longitude === "number" &&
    Number.isFinite(location.longitude) &&
    Math.abs(location.longitude) <= 180
  );
}

export function createMap(container, status) {
  let map = null;
  let markers = [];
  let pendingRoute = EMPTY;
  const config = window.BLANKET_MAP_CONFIG;
  const fail = (message) => {
    status.textContent = message;
  };

  try {
    if (
      !config?.apiKey ||
      !/^[a-z]{2}(-gov)?-[a-z]+-\d$/.test(config.region || "") ||
      !["Standard", "Monochrome"].includes(config.style || "Standard")
    ) {
      throw new Error("Map is not configured. Address details remain available.");
    }
    if (!window.maplibregl) {
      throw new Error("Map library unavailable. Address details remain available.");
    }
    const host = `maps.geo.${config.region}.amazonaws.com`;
    const url = `https://${host}/v2/styles/${config.style || "Standard"}/descriptor`;
    map = new window.maplibregl.Map({
      container,
      style: url,
      center: [73.8567, 18.5204],
      zoom: 11,
      attributionControl: false,
      transformRequest(requestUrl) {
        const parsed = new URL(requestUrl, url);
        if (
          parsed.protocol === "https:" &&
          parsed.hostname === host &&
          parsed.pathname.startsWith("/v2/")
        ) {
          parsed.searchParams.set("key", config.apiKey);
        }
        return { url: parsed.href };
      },
    });
    map.addControl(new window.maplibregl.AttributionControl({ compact: true }), "bottom-right");
    map.addControl(new window.maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.on("load", () => {
      map.addSource("delivery-route", { type: "geojson", data: pendingRoute });
      map.addLayer({
        id: "delivery-route-casing",
        type: "line",
        source: "delivery-route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#ffffff", "line-width": 8, "line-opacity": 0.92 },
      });
      map.addLayer({
        id: "delivery-route",
        type: "line",
        source: "delivery-route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#235789", "line-width": 4.5 },
      });
      status.textContent = "Map ready.";
    });
    map.on("error", () => fail("Map tiles unavailable. Address details remain available."));
  } catch (error) {
    fail(error.message || "Map unavailable. Address details remain available.");
  }

  function clearMarkers() {
    markers.forEach((marker) => marker.remove());
    markers = [];
  }

  function buildPopupContent(item) {
    const wrap = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = item.label || "Location";
    title.style.display = "block";
    wrap.appendChild(title);
    if (Array.isArray(item.details) && item.details.length > 0) {
      for (const line of item.details) {
        const row = document.createElement("div");
        row.textContent = String(line);
        row.style.fontSize = "0.78rem";
        row.style.fontWeight = "500";
        row.style.color = "#5e6660";
        row.style.marginTop = "2px";
        wrap.appendChild(row);
      }
    }
    return wrap;
  }

  function updateMarkers(items) {
    clearMarkers();
    if (!map) return;
    for (const item of items) {
      if (!validLocation(item.location)) continue;
      const element = document.createElement("div");
      const kindClass =
        item.kind === "shelter"
          ? "shelter"
          : item.kind === "other-point"
          ? "other-point"
          : "point";
      element.className = `map-marker map-marker-${kindClass}`;
      element.setAttribute("aria-label", item.label || item.kind);
      const popup = new window.maplibregl.Popup({ offset: 18 }).setDOMContent(
        buildPopupContent(item)
      );
      markers.push(
        new window.maplibregl.Marker({ element })
          .setLngLat([item.location.longitude, item.location.latitude])
          .setPopup(popup)
          .addTo(map)
      );
    }
  }

  function setRoute(geometry) {
    pendingRoute = geometry ? { type: "Feature", properties: {}, geometry } : EMPTY;
    if (map?.getSource("delivery-route")) {
      map.getSource("delivery-route").setData(pendingRoute);
    }
  }

  function fit(points) {
    if (!map || !points.length) return;
    if (points.length === 1) {
      map.jumpTo({ center: points[0], zoom: 13 });
      return;
    }
    const bounds = new window.maplibregl.LngLatBounds(points[0], points[0]);
    points.slice(1).forEach((point) => bounds.extend(point));
    map.fitBounds(bounds, { padding: 48, maxZoom: 14 });
  }

  return {
    updateMarkers,
    clearMarkers,
    setRoute,
    clearRoute: () => setRoute(null),
    fit,
    resize: () => map?.resize(),
    destroy() {
      clearMarkers();
      map?.remove();
      map = null;
    },
  };
}
