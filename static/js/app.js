(function () {
  "use strict";

  var initialEl = document.getElementById("initial-teams-data");
  if (!initialEl) return;

  var payload = JSON.parse(initialEl.textContent || "{}");
  var state = {
    teams: Array.isArray(payload.teams) ? payload.teams : [],
    stats: payload.stats || { total_teams: 0, total: 0, checked_in: 0, id_verified: 0, veg: 0, non_veg: 0 },
    activeFilter: "all",
    foodFilter: "all",
    searchQuery: "",
  };

  var gridEl = document.getElementById("team-grid");
  var emptyEl = document.getElementById("empty-state");
  var searchEl = document.getElementById("search-input");
  var foodFilterEl = document.getElementById("food-filter");
  var filterTabEls = Array.prototype.slice.call(document.querySelectorAll(".filter-tab"));

  var walkinModalEl = document.getElementById("walkin-modal");
  var walkinFormEl = document.getElementById("walkin-form");
  var walkinErrorEl = document.getElementById("walkin-error");
  var walkinLeaderEl = document.getElementById("walkin-leader-name");
  var openWalkinBtn = document.getElementById("open-walkin-btn");
  var closeWalkinBtn = document.getElementById("close-walkin-btn");
  var cancelWalkinBtn = document.getElementById("cancel-walkin-btn");
  var submitWalkinBtn = document.getElementById("submit-walkin-btn");

  function teamMatchesSearch(team, tokens) {
    if (tokens.length === 0) return true;
    var parts = [
      team.team_name,
      team.team_code,
      team.leader_name,
      team.school_or_org,
      team.contact_phone,
      team.contact_email,
      team.mentor_name,
      team.food_note_raw,
    ];
    for (var i = 0; i < team.members.length; i++) {
      var m = team.members[i];
      parts.push(m.full_name, m.attendee_id, m.email, m.food_preference, m.notes, m.role);
    }
    var haystack = parts.join(" ").toLowerCase();
    for (var j = 0; j < tokens.length; j++) {
      if (haystack.indexOf(tokens[j]) === -1) return false;
    }
    return true;
  }

  function teamMatchesFilters(team) {
    var st = team.stats || { total: 0, checked_in: 0, id_verified: 0 };
    if (state.activeFilter === "pending" && st.total > 0 && st.checked_in === st.total) return false;
    if (state.activeFilter === "complete" && (st.total === 0 || st.checked_in < st.total)) return false;
    if (state.activeFilter === "missing_id" && st.id_verified === st.total) return false;

    if (state.foodFilter !== "all") {
      var hasFood = false;
      for (var i = 0; i < team.members.length; i++) {
        if ((team.members[i].food_preference || "Unset") === state.foodFilter) {
          hasFood = true;
          break;
        }
      }
      if (!hasFood) return false;
    }

    var q = state.searchQuery.trim().toLowerCase();
    var tokens = q ? q.split(/\s+/) : [];
    return teamMatchesSearch(team, tokens);
  }

  function memberMatchesTokens(member, tokens) {
    if (tokens.length === 0) return false;
    var text = (member.full_name + " " + member.attendee_id + " " + member.food_preference).toLowerCase();
    for (var i = 0; i < tokens.length; i++) {
      if (text.indexOf(tokens[i]) !== -1) return true;
    }
    return false;
  }

  function buildTeamTile(team, tokens) {
    var st = team.stats || { total: 0, checked_in: 0, id_verified: 0 };
    var isComplete = st.total > 0 && st.checked_in === st.total;
    var isPartial = st.checked_in > 0 && st.checked_in < st.total;

    var tile = document.createElement("a");
    tile.href = "/teams/" + team.id;
    tile.className = "team-tile" + (isComplete ? " is-complete" : isPartial ? " is-partial" : "");

    var head = document.createElement("div");
    head.className = "team-tile-head";

    var titleGroup = document.createElement("div");
    var titleEl = document.createElement("h2");
    titleEl.className = "team-tile-title";
    titleEl.textContent = team.team_name;
    titleGroup.appendChild(titleEl);

    if (team.school_or_org) {
      var schoolEl = document.createElement("p");
      schoolEl.className = "team-tile-school";
      schoolEl.textContent = team.school_or_org;
      titleGroup.appendChild(schoolEl);
    }

    var pill = document.createElement("span");
    pill.className =
      "status-pill" +
      (isComplete ? " status-pill-success" : isPartial ? " status-pill-warning" : "");
    pill.textContent = st.checked_in + " / " + st.total;

    head.appendChild(titleGroup);
    head.appendChild(pill);
    tile.appendChild(head);

    var memberList = document.createElement("div");
    memberList.className = "team-tile-members";

    for (var i = 0; i < team.members.length; i++) {
      var m = team.members[i];
      var mRow = document.createElement("div");
      mRow.className = "tile-member-row";

      var dot = document.createElement("span");
      dot.className = "status-dot" + (m.checked_in ? " is-in" : m.id_verified ? " is-id" : "");

      var mName = document.createElement("span");
      mName.className = "tile-member-name" + (memberMatchesTokens(m, tokens) ? " is-match" : "");
      mName.textContent = m.full_name;

      mRow.appendChild(dot);
      mRow.appendChild(mName);
      memberList.appendChild(mRow);
    }

    tile.appendChild(memberList);
    return tile;
  }

  function renderGrid() {
    var q = state.searchQuery.trim().toLowerCase();
    var tokens = q ? q.split(/\s+/) : [];
    var filtered = [];
    for (var i = 0; i < state.teams.length; i++) {
      if (teamMatchesFilters(state.teams[i])) {
        filtered.push(state.teams[i]);
      }
    }

    gridEl.innerHTML = "";
    var frag = document.createDocumentFragment();
    for (var j = 0; j < filtered.length; j++) {
      frag.appendChild(buildTeamTile(filtered[j], tokens));
    }
    gridEl.appendChild(frag);

    if (filtered.length === 0) {
      emptyEl.classList.remove("hidden");
    } else {
      emptyEl.classList.add("hidden");
    }
  }

  function openWalkinModal() {
    walkinErrorEl.classList.add("hidden");
    walkinErrorEl.textContent = "";
    walkinFormEl.reset();
    var checkinDefault = walkinFormEl.querySelector('input[data-flag-key="checked_in"]');
    if (checkinDefault) checkinDefault.checked = true;
    walkinModalEl.classList.remove("hidden");
    walkinLeaderEl.focus();
  }

  function closeWalkinModal() {
    walkinModalEl.classList.add("hidden");
    searchEl.focus();
  }

  searchEl.addEventListener("input", function () {
    state.searchQuery = searchEl.value;
    renderGrid();
  });

  foodFilterEl.addEventListener("change", function () {
    state.foodFilter = foodFilterEl.value;
    renderGrid();
  });

  for (var i = 0; i < filterTabEls.length; i++) {
    filterTabEls[i].addEventListener("click", function () {
      state.activeFilter = this.getAttribute("data-filter");
      for (var k = 0; k < filterTabEls.length; k++) {
        var active = filterTabEls[k] === this;
        filterTabEls[k].classList.toggle("is-active", active);
        filterTabEls[k].setAttribute("aria-selected", active ? "true" : "false");
      }
      renderGrid();
    });
  }

  openWalkinBtn.addEventListener("click", openWalkinModal);
  closeWalkinBtn.addEventListener("click", closeWalkinModal);
  cancelWalkinBtn.addEventListener("click", closeWalkinModal);
  walkinModalEl.addEventListener("click", function (evt) {
    if (evt.target === walkinModalEl) closeWalkinModal();
  });

  walkinFormEl.addEventListener("submit", function (evt) {
    evt.preventDefault();
    walkinErrorEl.classList.add("hidden");
    submitWalkinBtn.disabled = true;

    var idCheck = walkinFormEl.querySelector('input[data-flag-key="id_verified"]');
    var inCheck = walkinFormEl.querySelector('input[data-flag-key="checked_in"]');
    var leader = walkinFormEl.elements.leader_name.value.trim();
    var membersRaw = walkinFormEl.elements.members.value.trim();
    var membersList = [leader];
    if (membersRaw) {
      var extras = membersRaw.split(",");
      for (var m = 0; m < extras.length; m++) {
        var clean = extras[m].trim();
        if (clean) membersList.push(clean);
      }
    }

    fetch("/api/teams/walkin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        team_name: walkinFormEl.elements.team_name.value.trim(),
        leader_name: leader,
        members: membersList,
        school_or_org: walkinFormEl.elements.school_or_org.value.trim(),
        food_preference: walkinFormEl.elements.food_preference.value,
        id_verified: Boolean(idCheck && idCheck.checked),
        checked_in: Boolean(inCheck && inCheck.checked),
        notes: walkinFormEl.elements.notes.value.trim(),
      }),
    })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) throw new Error(data.error || "Could not create walk-in team.");
          return data;
        });
      })
      .then(function (data) {
        window.location.href = "/teams/" + data.team.id;
      })
      .catch(function (err) {
        submitWalkinBtn.disabled = false;
        walkinErrorEl.textContent = err.message || "Failed to save walk-in team.";
        walkinErrorEl.classList.remove("hidden");
      });
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") {
      if (!walkinModalEl.classList.contains("hidden")) {
        closeWalkinModal();
        return;
      }
      if (document.activeElement === searchEl && searchEl.value) {
        searchEl.value = "";
        state.searchQuery = "";
        renderGrid();
      }
      return;
    }

    if (evt.key === "/" && !evt.ctrlKey && !evt.metaKey && !evt.altKey) {
      var tag = document.activeElement ? document.activeElement.tagName.toLowerCase() : "";
      if (tag !== "input" && tag !== "textarea" && tag !== "select") {
        evt.preventDefault();
        searchEl.focus();
      }
    }
  });

  renderGrid();
})();
