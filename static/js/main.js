document.addEventListener("DOMContentLoaded", () => {
  // 1. Mobile Navigation Toggle
  const navToggle = document.getElementById("navToggle");
  const navInner = document.getElementById("navInner");
  if (navToggle && navInner) {
    navToggle.addEventListener("click", () => {
      navInner.classList.toggle("open");
    });
  }

  // 2. Dashboard / Admin Tabs
  document.querySelectorAll("[data-tab-group]").forEach((group) => {
    const buttons = group.querySelectorAll(".tab-btn");
    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetId = btn.getAttribute("data-tab-target");
        const container = group.parentElement;
        buttons.forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        container.querySelectorAll(":scope > .tab-panel").forEach((panel) => {
          panel.classList.toggle("active", panel.id === targetId);
        });
      });
    });
  });

  // 3. Password Match Validation on Register Page
  const regForm = document.getElementById("registerForm");
  if (regForm) {
    regForm.addEventListener("submit", (e) => {
      const pw = document.getElementById("password").value;
      const cpw = document.getElementById("confirm_password").value;
      if (pw !== cpw) {
        e.preventDefault();
        alert("Passwords do not match. Please re-enter carefully.");
      }
    });
  }

  // 4. Report Page: Live Image Preview + AI Auto-Classifier
  const imageInput = document.getElementById("itemImageInput");
  const previewWrap = document.getElementById("imagePreviewWrap");
  const previewImg = document.getElementById("imagePreview");
  const aiPanel = document.getElementById("aiClassifyPanel");
  const aiResultText = document.getElementById("aiClassifyResult");
  const aiTagsContainer = document.getElementById("aiTagsContainer");
  const categorySelect = document.getElementById("categorySelect");
  const titleInput = document.getElementById("titleInput");
  const descInput = document.getElementById("descInput");

  async function runAIClassifier() {
    if (!aiPanel || !aiResultText) return;
    const formData = new FormData();
    if (imageInput && imageInput.files && imageInput.files[0]) {
      formData.append("image", imageInput.files[0]);
    }
    if (titleInput) formData.append("title", titleInput.value);
    if (descInput) formData.append("description", descInput.value);

    aiPanel.style.display = "block";
    aiResultText.textContent = "Analyzing visual features & keywords with ReFind AI...";

    try {
      const res = await fetch("/api/ai/classify", { method: "POST", body: formData });
      const data = await res.json();
      aiResultText.innerHTML = `Suggested Category: <strong>${data.suggested_category}</strong> (${data.confidence}% confidence) &bull; Color: <strong>${data.dominant_color}</strong>`;
      if (aiTagsContainer && Array.isArray(data.tags)) {
        aiTagsContainer.innerHTML = data.tags
          .map((t) => `<span class="badge badge-info">${t}</span>`)
          .join(" ");
      }
      if (categorySelect && data.suggested_category && !categorySelect.dataset.userEdited) {
        categorySelect.value = data.suggested_category;
      }
    } catch (err) {
      aiResultText.textContent = "AI preview unavailable offline; classification will run on submit.";
    }
  }

  if (categorySelect) {
    categorySelect.addEventListener("change", () => {
      categorySelect.dataset.userEdited = "true";
    });
  }

  if (imageInput) {
    imageInput.addEventListener("change", () => {
      const file = imageInput.files[0];
      if (file && previewImg && previewWrap) {
        const reader = new FileReader();
        reader.onload = (ev) => {
          previewImg.src = ev.target.result;
          previewWrap.style.display = "block";
        };
        reader.readAsDataURL(file);
        runAIClassifier();
      }
    });
  }

  const aiTriggerBtn = document.getElementById("aiSuggestBtn");
  if (aiTriggerBtn) {
    aiTriggerBtn.addEventListener("click", runAIClassifier);
  }

  // 5. Interactive Location Picker (Google Maps API with Leaflet + OpenStreetMap fallback)
  const pickerEl = document.getElementById("locationMapPicker");
  if (pickerEl) {
    const latInput = document.getElementById("latitudeInput");
    const lngInput = document.getElementById("longitudeInput");
    const locNameInput = document.getElementById("locationNameInput");
    const locAddressInput = document.getElementById("locationAddressInput");
    const searchInput = document.getElementById("locationSearchInput");
    const searchBtn = document.getElementById("locationSearchBtn");
    const searchResultsEl = document.getElementById("locationSearchResults");
    const useCurrentBtn = document.getElementById("useCurrentLocBtn");
    const selectedDisplay = document.getElementById("selectedLocationDisplay");
    const confirmBtn = document.getElementById("confirmLocationBtn");
    const clearBtn = document.getElementById("clearLocationBtn");
    const confirmedBadge = document.getElementById("locationConfirmedBadge");
    const confirmedInput = document.getElementById("locationConfirmedInput");
    const nearbyRadiusSelect = document.getElementById("nearbyRadiusSelect");
    const loadNearbyBtn = document.getElementById("loadNearbyPlacesBtn");
    const nearbyPlacesListEl = document.getElementById("nearbyPlacesList");

    const worldCenter = [20.5937, 78.9629];
    const worldZoom = 5;
    const useGoogleMaps = Boolean(
      window.REFIND_GOOGLE_MAPS_KEY && window.google && window.google.maps
    );

    let leafletMap = null;
    let leafletMarker = null;
    let nearbyLayerGroup = null;
    let googleMap = null;
    let googleMarker = null;
    let autoFilledName = "";

    const POI_STYLES = {
      college: { color: "#2563eb", code: "C" },
      school: { color: "#0ea5e9", code: "S" },
      railway: { color: "#7c3aed", code: "R" },
      bus: { color: "#d97706", code: "B" },
      hospital: { color: "#e11d48", code: "H" },
      public: { color: "#059669", code: "P" },
    };

    function updateStatusUI(label, address, confirmed) {
      if (locAddressInput && address !== null && address !== undefined) {
        locAddressInput.value = address;
      }
      if (selectedDisplay) {
        if (!label && (!latInput || !latInput.value)) {
          selectedDisplay.textContent = "Search any place above, click the map, or use GPS to drop a marker.";
        } else {
          selectedDisplay.textContent =
            address && address !== label ? `${label} — ${address}` : label || `${latInput.value}, ${lngInput.value}`;
        }
      }
      if (confirmedBadge) {
        if (confirmed) {
          confirmedBadge.textContent = "Location Confirmed";
          confirmedBadge.className = "badge badge-emerald";
        } else if (latInput && latInput.value && lngInput && lngInput.value) {
          confirmedBadge.textContent = "Pin Selected (Click Confirm)";
          confirmedBadge.className = "badge badge-amber";
        } else {
          confirmedBadge.textContent = "No Pin Selected";
          confirmedBadge.className = "badge badge-muted";
        }
      }
      if (confirmedInput) {
        confirmedInput.value = confirmed ? "1" : "0";
      }
    }

    async function loadNearbyPlaces(lat, lng) {
      if (!nearbyPlacesListEl || Number.isNaN(lat) || Number.isNaN(lng)) return;
      const radius = nearbyRadiusSelect ? nearbyRadiusSelect.value : "1500";
      nearbyPlacesListEl.style.display = "flex";
      nearbyPlacesListEl.innerHTML = '<span style="font-size:0.8rem;color:var(--text-muted);">Loading nearby colleges, stations &amp; public places...</span>';

      try {
        const res = await fetch(
          `/api/locations/nearby?lat=${encodeURIComponent(lat.toFixed(6))}&lng=${encodeURIComponent(lng.toFixed(6))}&radius=${encodeURIComponent(radius)}`
        );
        const data = await res.json();
        const places = data.places || [];

        if (nearbyLayerGroup) {
          nearbyLayerGroup.clearLayers();
        }

        if (!places.length) {
          nearbyPlacesListEl.innerHTML = `<span style="font-size:0.8rem;color:var(--text-muted);">${data.error || "No OpenStreetMap POIs returned within this radius."}</span>`;
          return;
        }

        nearbyPlacesListEl.innerHTML = places
          .slice(0, 14)
          .map(
            (p, idx) =>
              `<button type="button" class="nearby-chip" data-poi-idx="${idx}" title="${p.category_label} (${p.distance_m}m)">
                <span class="poi-dot poi-${p.category}"></span>
                <span>${p.name}</span>
                <small style="color:var(--text-muted);">${p.distance_m}m</small>
              </button>`
          )
          .join("");

        places.forEach((p) => {
          if (leafletMap && nearbyLayerGroup && typeof L !== "undefined") {
            const st = POI_STYLES[p.category] || POI_STYLES.public;
            const poiIcon = L.divIcon({
              className: "",
              html: `<div class="custom-poi-icon" style="width:24px;height:24px;background:${st.color};">${st.code}</div>`,
              iconSize: [24, 24],
              iconAnchor: [12, 12],
            });
            const m = L.marker([p.lat, p.lng], { icon: poiIcon }).addTo(nearbyLayerGroup);
            m.bindPopup(
              `<strong>${p.name}</strong><br><small>${p.category_label} &bull; ${p.distance_m}m away</small><br><small>${p.address}</small>`
            );
            m.on("click", () => {
              m.openPopup();
            });
          }
        });

        nearbyPlacesListEl.querySelectorAll(".nearby-chip").forEach((chip) => {
          chip.addEventListener("click", () => {
            const chosen = places[parseInt(chip.dataset.poiIdx, 10)];
            setPin(chosen.lat, chosen.lng, chosen.name, `${chosen.name}, ${chosen.address}`, true, false);
          });
        });
      } catch (err) {
        nearbyPlacesListEl.innerHTML = '<span style="font-size:0.8rem;color:var(--rose);">Unable to reach Overpass nearby places API right now.</span>';
      }
    }

    async function reverseGeocode(lat, lng, forceLabelUpdate = false) {
      try {
        const res = await fetch(
          `/api/locations/reverse?lat=${encodeURIComponent(lat.toFixed(6))}&lng=${encodeURIComponent(lng.toFixed(6))}`
        );
        if (!res.ok) return;
        const data = await res.json();
        if (locNameInput && (forceLabelUpdate || !locNameInput.value.trim() || locNameInput.value.trim() === autoFilledName)) {
          locNameInput.value = data.label;
          autoFilledName = data.label;
        }
        updateStatusUI(data.label, data.address, false);
      } catch (err) {
        updateStatusUI(`Pin (${lat.toFixed(4)}, ${lng.toFixed(4)})`, `Coordinates: ${lat.toFixed(6)}, ${lng.toFixed(6)}`, false);
      }
    }

    function setPin(lat, lng, label = null, address = null, skipReverse = false, fetchNearby = true) {
      if (latInput) latInput.value = lat.toFixed(6);
      if (lngInput) lngInput.value = lng.toFixed(6);

      if (label && locNameInput) {
        locNameInput.value = label;
        autoFilledName = label;
      }

      if (useGoogleMaps && googleMap) {
        const pos = { lat, lng };
        if (googleMarker) {
          googleMarker.setPosition(pos);
          if (!googleMarker.getMap()) googleMarker.setMap(googleMap);
        } else {
          googleMarker = new google.maps.Marker({
            position: pos,
            map: googleMap,
            draggable: true,
            title: label || "Drag to adjust location",
          });
          googleMarker.addListener("dragend", (ev) => {
            const p = ev.latLng;
            setPin(p.lat(), p.lng(), null, null, false, true);
          });
        }
        googleMap.panTo(pos);
        googleMap.setZoom(16);
      } else if (leafletMap) {
        if (leafletMarker) {
          leafletMarker.setLatLng([lat, lng]);
          if (!leafletMap.hasLayer(leafletMarker)) leafletMarker.addTo(leafletMap);
        } else {
          leafletMarker = L.marker([lat, lng], { draggable: true }).addTo(leafletMap);
          leafletMarker.on("dragend", () => {
            const pos = leafletMarker.getLatLng();
            setPin(pos.lat, pos.lng, null, null, false, true);
          });
        }
        leafletMarker
          .bindPopup(`<strong>${label || "Selected Location"}</strong>${address ? `<br><small>${address}</small>` : ""}<br><small>Drag pin to fine-tune</small>`)
          .openPopup();
        leafletMap.setView([lat, lng], 16);
      }

      if (label) {
        updateStatusUI(label, address || label, false);
      } else if (!skipReverse) {
        updateStatusUI(`Selected (${lat.toFixed(4)}, ${lng.toFixed(4)})`, `Coordinates: ${lat.toFixed(6)}, ${lng.toFixed(6)}`, false);
        reverseGeocode(lat, lng, false);
      }

      if (fetchNearby) {
        loadNearbyPlaces(lat, lng);
      }
    }

    if (useGoogleMaps) {
      googleMap = new google.maps.Map(pickerEl, {
        center: { lat: worldCenter[0], lng: worldCenter[1] },
        zoom: worldZoom,
      });
      googleMap.addListener("click", (e) => {
        setPin(e.latLng.lat(), e.latLng.lng(), null, null, false, true);
      });
      if (searchInput && google.maps.places && google.maps.places.Autocomplete) {
        const ac = new google.maps.places.Autocomplete(searchInput);
        ac.addListener("place_changed", () => {
          const place = ac.getPlace();
          if (place && place.geometry && place.geometry.location) {
            const lat = place.geometry.location.lat();
            const lng = place.geometry.location.lng();
            setPin(lat, lng, place.name || place.formatted_address, place.formatted_address || "", true, true);
          }
        });
      }
    } else if (typeof L !== "undefined") {
      leafletMap = L.map("locationMapPicker", { zoomControl: true }).setView(worldCenter, worldZoom);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(leafletMap);
      nearbyLayerGroup = L.layerGroup().addTo(leafletMap);

      leafletMap.on("click", (e) => {
        setPin(e.latlng.lat, e.latlng.lng, null, null, false, true);
      });
      window.addEventListener("resize", () => {
        leafletMap.invalidateSize();
      });
    } else {
      pickerEl.innerHTML =
        '<div style="padding:1.25rem;color:#475569;font-size:0.9rem;">Map tiles require internet. You can still search worldwide locations above or enter latitude/longitude manually.</div>';
    }

    async function runLocationSearch() {
      if (!searchInput || !searchResultsEl) return;
      const q = searchInput.value.trim();
      if (q.length < 2) {
        searchResultsEl.style.display = "block";
        searchResultsEl.innerHTML = '<div style="padding:0.55rem 0.75rem;font-size:0.84rem;color:var(--text-muted);">Please enter at least 2 characters to search worldwide places.</div>';
        return;
      }
      searchResultsEl.style.display = "block";
      searchResultsEl.innerHTML = '<div style="padding:0.55rem 0.75rem;font-size:0.84rem;color:var(--text-muted);">Searching OpenStreetMap worldwide...</div>';
      try {
        const res = await fetch(`/api/locations/search?q=${encodeURIComponent(q)}`);
        const data = await res.json();
        const items = data.results || [];
        if (!items.length) {
          searchResultsEl.innerHTML = `<div style="padding:0.55rem 0.75rem;font-size:0.84rem;color:var(--rose);">${data.error || "No matching places found. Check spelling or click directly on the map."}</div>`;
          return;
        }
        // Automatically select and show the top match while presenting all matching suggestions
        setPin(items[0].lat, items[0].lng, items[0].label, items[0].address, true, true);

        searchResultsEl.innerHTML = items
          .map(
            (r, idx) =>
              `<button type="button" class="location-result-item" data-idx="${idx}">
                <strong style="font-size:0.88rem;color:var(--text);">${r.label} ${idx === 0 ? '<span class="badge badge-info" style="font-size:0.68rem;">Top Match</span>' : ""}</strong>
                <span style="font-size:0.78rem;color:var(--text-muted);">${r.address}</span>
              </button>`
          )
          .join("");
        searchResultsEl.querySelectorAll(".location-result-item").forEach((btn) => {
          btn.addEventListener("click", () => {
            const chosen = items[parseInt(btn.dataset.idx, 10)];
            setPin(chosen.lat, chosen.lng, chosen.label, chosen.address, true, true);
            searchResultsEl.style.display = "none";
          });
        });
      } catch (err) {
        searchResultsEl.innerHTML = '<div style="padding:0.55rem 0.75rem;font-size:0.84rem;color:var(--rose);">Unable to reach geocoding service right now. Click the map directly to place a pin.</div>';
      }
    }

    if (searchBtn) {
      searchBtn.addEventListener("click", runLocationSearch);
    }
    if (searchInput) {
      searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          runLocationSearch();
        }
      });
    }

    if (loadNearbyBtn) {
      loadNearbyBtn.addEventListener("click", () => {
        let latVal = parseFloat(latInput ? latInput.value : "");
        let lngVal = parseFloat(lngInput ? lngInput.value : "");
        if ((Number.isNaN(latVal) || Number.isNaN(lngVal)) && leafletMap) {
          const c = leafletMap.getCenter();
          latVal = c.lat;
          lngVal = c.lng;
        }
        if (!Number.isNaN(latVal) && !Number.isNaN(lngVal)) {
          loadNearbyPlaces(latVal, lngVal);
        }
      });
    }

    if (useCurrentBtn) {
      useCurrentBtn.addEventListener("click", () => {
        if (!navigator.geolocation) {
          updateStatusUI("Geolocation is not supported by your browser.", "", false);
          return;
        }
        useCurrentBtn.disabled = true;
        useCurrentBtn.textContent = "Locating...";
        navigator.geolocation.getCurrentPosition(
          (pos) => {
            useCurrentBtn.disabled = false;
            useCurrentBtn.textContent = "Use My Current Location";
            setPin(pos.coords.latitude, pos.coords.longitude, null, null, false, true);
          },
          (err) => {
            useCurrentBtn.disabled = false;
            useCurrentBtn.textContent = "Use My Current Location";
            if (selectedDisplay) {
              selectedDisplay.textContent =
                err.code === 1
                  ? "Location permission denied. Search a place or click on the map instead."
                  : "Could not detect current device location. Search a place or click on the map.";
            }
          },
          { enableHighAccuracy: true, timeout: 8000 }
        );
      });
    }

    if (confirmBtn) {
      confirmBtn.addEventListener("click", () => {
        const latVal = parseFloat(latInput ? latInput.value : "");
        const lngVal = parseFloat(lngInput ? lngInput.value : "");
        if (Number.isNaN(latVal) || Number.isNaN(lngVal) || latVal < -90 || latVal > 90 || lngVal < -180 || lngVal > 180) {
          if (selectedDisplay) {
            selectedDisplay.textContent = "Please search a place, click the map, or use GPS before confirming.";
          }
          return;
        }
        const label = (locNameInput && locNameInput.value.trim()) || `Pinned (${latVal.toFixed(4)}, ${lngVal.toFixed(4)})`;
        const addr = (locAddressInput && locAddressInput.value) || selectedDisplay?.textContent || label;
        updateStatusUI(label, addr, true);
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        if (latInput) latInput.value = "";
        if (lngInput) lngInput.value = "";
        if (locAddressInput) locAddressInput.value = "";
        if (searchInput) searchInput.value = "";
        if (searchResultsEl) searchResultsEl.style.display = "none";
        if (nearbyPlacesListEl) nearbyPlacesListEl.style.display = "none";
        if (nearbyLayerGroup) nearbyLayerGroup.clearLayers();
        if (leafletMap && leafletMarker && leafletMap.hasLayer(leafletMarker)) {
          leafletMap.removeLayer(leafletMarker);
          leafletMarker = null;
        }
        if (googleMarker) {
          googleMarker.setMap(null);
          googleMarker = null;
        }
        updateStatusUI("", "", false);
      });
    }
  }

  // 6. Search Page OpenStreetMap Results Map (Distinct Lost & Found Markers)
  const searchMapEl = document.getElementById("searchResultsMap");
  if (searchMapEl && typeof L !== "undefined" && window.REFIND_MAP_ITEMS) {
    const items = window.REFIND_MAP_ITEMS;
    const center = items.length ? [items[0].lat, items[0].lng] : [20.5937, 78.9629];
    const map = L.map("searchResultsMap").setView(center, items.length ? 14 : 5);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(map);

    const bounds = [];
    items.forEach((it) => {
      bounds.push([it.lat, it.lng]);
      const isLost = it.report_type === "lost";
      const icon = L.divIcon({
        className: "",
        html: `<div class="custom-poi-icon" style="width:26px;height:26px;background:${isLost ? "#e11d48" : "#059669"};">${isLost ? "L" : "F"}</div>`,
        iconSize: [26, 26],
        iconAnchor: [13, 13],
      });
      const m = L.marker([it.lat, it.lng], { icon }).addTo(map);
      m.bindPopup(
        `<strong>${it.report_type.toUpperCase()}: ${it.title}</strong><br>${it.location_name}<br><a href="${it.url}">View & AI Matches &rarr;</a>`
      );
    });
    if (bounds.length === 1) {
      map.setView(bounds[0], 15);
    } else if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [25, 25], maxZoom: 16 });
    }
  }

  // 7. Single Item Detail Map + View Location on Map Button
  const detailMapEl = document.getElementById("itemDetailMap");
  const viewLocBtn = document.getElementById("viewLocationMapBtn");
  const mapContainerEl = document.getElementById("itemMapContainer");
  if (detailMapEl) {
    const lat = parseFloat(detailMapEl.dataset.lat);
    const lng = parseFloat(detailMapEl.dataset.lng);
    const title = detailMapEl.dataset.title || "Item Location";
    const locLabel = detailMapEl.dataset.location || title;
    const isApprox = detailMapEl.dataset.approx === "true";
    const useGoogleDetail = Boolean(
      window.REFIND_GOOGLE_MAPS_KEY && window.google && window.google.maps
    );

    if (!isNaN(lat) && !isNaN(lng)) {
      if (useGoogleDetail) {
        const gMap = new google.maps.Map(detailMapEl, {
          center: { lat, lng },
          zoom: isApprox ? 14 : 15,
        });
        const pin = new google.maps.Marker({ position: { lat, lng }, map: gMap, title: locLabel });
        const info = new google.maps.InfoWindow({
          content: `<strong>${isApprox ? "Approximate Area" : "Reported Location"}:</strong> ${locLabel}`,
        });
        info.open(gMap, pin);
        if (isApprox) {
          new google.maps.Circle({
            map: gMap,
            center: { lat, lng },
            radius: 450,
            fillColor: "#2563eb",
            fillOpacity: 0.16,
            strokeColor: "#2563eb",
          });
        }
        if (viewLocBtn && mapContainerEl) {
          viewLocBtn.addEventListener("click", () => {
            mapContainerEl.scrollIntoView({ behavior: "smooth", block: "center" });
            google.maps.event.trigger(gMap, "resize");
            gMap.setCenter({ lat, lng });
            info.open(gMap, pin);
          });
        }
      } else if (typeof L !== "undefined") {
        const map = L.map("itemDetailMap").setView([lat, lng], isApprox ? 14 : 15);
        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
          attribution: "&copy; OpenStreetMap contributors",
        }).addTo(map);
        const bounds = [[lat, lng]];
        const primaryPin = L.marker([lat, lng]).addTo(map);
        if (isApprox) {
          L.circle([lat, lng], {
            radius: 450,
            color: "#2563eb",
            fillColor: "#2563eb",
            fillOpacity: 0.18,
          }).addTo(map);
          primaryPin.bindPopup(`<strong>Approximate Area:</strong> ${locLabel}`).openPopup();
        } else {
          primaryPin.bindPopup(`<strong>Reported Location:</strong> ${locLabel}`).openPopup();
        }

        const nearby = window.REFIND_NEARBY_MATCHES || [];
        nearby.forEach((m) => {
          if (m.lat != null && m.lng != null) {
            bounds.push([m.lat, m.lng]);
            const distLabel =
              m.distance_km != null
                ? m.distance_km < 1.0
                  ? ` (${Math.round(m.distance_km * 1000)}m away)`
                  : ` (${m.distance_km} km away)`
                : "";
            L.circleMarker([m.lat, m.lng], {
              radius: 8,
              color: "#7c3aed",
              fillColor: "#7c3aed",
              fillOpacity: 0.85,
            })
              .addTo(map)
              .bindPopup(
                `<strong>${m.overall_score}% Match: ${m.title}</strong><br>${m.location_name}${distLabel}<br><a href="${m.url}">View Match &rarr;</a>`
              );
          }
        });

        if (bounds.length > 1) {
          map.fitBounds(bounds, { padding: [25, 25], maxZoom: 16 });
        }

        if (viewLocBtn && mapContainerEl) {
          viewLocBtn.addEventListener("click", () => {
            mapContainerEl.scrollIntoView({ behavior: "smooth", block: "center" });
            setTimeout(() => {
              map.invalidateSize();
              map.setView([lat, lng], isApprox ? 14 : 16);
              primaryPin.openPopup();
            }, 180);
          });
        }
      }
    }
  }

  // 8. Lost-Item Location Heatmap
  const heatmapEl = document.getElementById("lostHeatmapMap");
  if (heatmapEl && typeof L !== "undefined" && window.REFIND_HEAT_POINTS) {
    const pts = window.REFIND_HEAT_POINTS;
    const center = pts.length ? [pts[0].lat, pts[0].lng] : [20.5937, 78.9629];
    const map = L.map("lostHeatmapMap").setView(center, pts.length ? 14 : 5);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(map);

    const heatData = pts
      .filter((p) => p.type === "lost")
      .map((p) => [p.lat, p.lng, 0.9]);

    if (typeof L.heatLayer === "function" && heatData.length) {
      L.heatLayer(heatData, { radius: 32, blur: 20, maxZoom: 17 }).addTo(map);
    }

    const bounds = [];
    pts.forEach((p) => {
      bounds.push([p.lat, p.lng]);
      const isLost = p.type === "lost";
      L.circle([p.lat, p.lng], {
        radius: isLost ? 140 : 85,
        color: isLost ? "#e11d48" : "#059669",
        fillColor: isLost ? "#e11d48" : "#059669",
        fillOpacity: isLost ? 0.25 : 0.16,
        weight: 1.5,
      })
        .addTo(map)
        .bindPopup(
          `<strong>${p.type.toUpperCase()}: ${p.title}</strong><br>${p.location_name}<br><a href="${p.url}">Inspect Item &rarr;</a>`
        );
    });
    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
    }
  }

  // 9. Return Option Helper on Report Found Page
  const returnSelect = document.getElementById("return_option");
  const collLoc = document.getElementById("collection_location");
  const collDt = document.getElementById("collection_datetime");
  const retInstr = document.getElementById("return_instructions");
  if (returnSelect && collLoc && collDt && retInstr) {
    const updatePlaceholders = () => {
      const val = returnSelect.value;
      if (val === "direct_collection") {
        collLoc.placeholder = "Safe public spot (e.g., Library Main Entrance / Cafeteria Desk)";
        collDt.placeholder = "Proposed Date & Time (e.g., 2026-12-15 04:00 PM)";
        retInstr.placeholder = "How owner & finder will meet safely after verification";
      } else if (val === "college_office") {
        collLoc.placeholder = "e.g., Central Campus Security & Lost and Found Office, Block A";
        collDt.placeholder = "Office Hours (e.g., Mon-Sat 9:00 AM - 6:00 PM)";
        retInstr.placeholder = "e.g., Present Student ID card and hidden identifying proof at desk";
      } else {
        collLoc.placeholder = "City / Pickup area for manual courier dispatch";
        collDt.placeholder = "Estimated dispatch window (e.g., Within 24 hours of verification)";
        retInstr.placeholder = "Arrange courier manually via secure messaging (no automatic charges)";
      }
    };
    returnSelect.addEventListener("change", updatePlaceholders);
    updatePlaceholders();
  }
});
