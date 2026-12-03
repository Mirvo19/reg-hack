(function () {
  "use strict";

  var initialEl = document.getElementById("initial-team-data");
  if (!initialEl) return;

  var payload = JSON.parse(initialEl.textContent || "{}");
  var state = {
    team: payload.team,
    checklistItems: Array.isArray(payload.checklistItems) ? payload.checklistItems : [],
    foodOptions: Array.isArray(payload.foodOptions) ? payload.foodOptions : ["Unset", "Veg", "Non-Veg", "Vegan", "Other"],
    editingNoteId: null,
  };

  var gridEl = document.getElementById("member-grid");
  var statusBannerEl = document.getElementById("status-banner");
  var statCheckedEl = document.getElementById("team-stat-checked");
  var statIdEl = document.getElementById("team-stat-id");

  var titleRowEl = document.getElementById("team-title-row");
  var titleHeadingEl = document.getElementById("team-name-heading");
  var renameBtn = document.getElementById("rename-team-btn");
  var renameFormEl = document.getElementById("rename-team-form");
  var renameInputEl = document.getElementById("rename-team-input");
  var saveRenameBtn = document.getElementById("save-rename-btn");
  var cancelRenameBtn = document.getElementById("cancel-rename-btn");

  var memberModalEl = document.getElementById("member-modal");
  var memberFormEl = document.getElementById("member-form");
  var memberErrorEl = document.getElementById("member-error");
  var memberNameEl = document.getElementById("member-name");
  var openMemberBtn = document.getElementById("open-member-btn");
  var closeMemberBtn = document.getElementById("close-member-btn");
  var cancelMemberBtn = document.getElementById("cancel-member-btn");
  var submitMemberBtn = document.getElementById("submit-member-btn");

  function showBanner(message, includeLoginLink) {
    statusBannerEl.innerHTML = "";
    statusBannerEl.appendChild(document.createTextNode(message + " "));
    if (includeLoginLink) {
      var link = document.createElement("a");
      link.href = "/login";
      link.textContent = "Log in again";
      statusBannerEl.appendChild(link);
    }
    statusBannerEl.classList.remove("hidden");
  }

  function clearBanner() {
    statusBannerEl.classList.add("hidden");
    statusBannerEl.textContent = "";
  }

  function formatShortTime(isoString) {
    if (!isoString) return "";
    var date = new Date(isoString);
    if (isNaN(date.getTime())) return isoString;
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function getFlagValue(member, key) {
    if (key === "checked_in") return Boolean(member.checked_in);
    if (key === "id_verified") return Boolean(member.id_verified);
    var extra = member.extra_flags && member.extra_flags[key];
    return Boolean(extra && extra.value);
  }

  function renderTeamStats(teamStats) {
    if (!teamStats) return;
    state.team.stats = teamStats;
    statCheckedEl.textContent = teamStats.checked_in + " / " + teamStats.total;
    statIdEl.textContent = teamStats.id_verified + " / " + teamStats.total;
  }

  function upsertMember(updatedMember) {
    var replaced = false;
    for (var i = 0; i < state.team.members.length; i++) {
      if (state.team.members[i].id === updatedMember.id) {
        if (!updatedMember.other_mentor_teams && state.team.members[i].other_mentor_teams) {
          updatedMember.other_mentor_teams = state.team.members[i].other_mentor_teams;
        }
        state.team.members[i] = updatedMember;
        replaced = true;
        break;
      }
    }
    if (!replaced) {
      state.team.members.push(updatedMember);
    }
  }

  function buildMemberTile(member) {
    var tile = document.createElement("article");
    tile.className = "member-tile" + (member.checked_in ? " is-checked-in" : "");
    tile.setAttribute("data-member-id", String(member.id));

    var head = document.createElement("div");
    head.className = "member-tile-head";

    var nameEl = document.createElement("h3");
    nameEl.className = "member-name";
    nameEl.textContent = member.full_name;
    head.appendChild(nameEl);

    var badges = document.createElement("div");
    badges.className = "member-head-badges";

    if (member.role === "mentor") {
      var roleEl = document.createElement("span");
      roleEl.className = "role-badge role-mentor";
      roleEl.textContent = "Mentor";
      badges.appendChild(roleEl);
    }

    if (member.checked_in && member.checked_in_at) {
      var timeEl = document.createElement("span");
      timeEl.className = "checkin-time";
      timeEl.title = member.checked_in_at;
      timeEl.textContent = formatShortTime(member.checked_in_at);
      badges.appendChild(timeEl);
    }

    if (badges.childNodes.length > 0) {
      head.appendChild(badges);
    }
    tile.appendChild(head);

    if (Array.isArray(member.other_mentor_teams) && member.other_mentor_teams.length > 0) {
      var sharedEl = document.createElement("div");
      sharedEl.className = "mentor-shared-note";
      sharedEl.appendChild(document.createTextNode("Also mentor in "));

      for (var s = 0; s < member.other_mentor_teams.length; s++) {
        var ot = member.other_mentor_teams[s];
        if (s > 0) sharedEl.appendChild(document.createTextNode(", "));
        var link = document.createElement("a");
        link.href = "/teams/" + ot.team_id;
        link.className = "shared-team-link";
        link.textContent = ot.team_name;
        sharedEl.appendChild(link);
        if (ot.checked_in) {
          sharedEl.appendChild(document.createTextNode(" (Checked In)"));
        }
      }
      tile.appendChild(sharedEl);
    }

    var foodSelect = document.createElement("select");
    foodSelect.id = "food-select-" + member.id;
    foodSelect.className = "select-input";
    foodSelect.setAttribute("aria-label", "Food preference for " + member.full_name);
    for (var f = 0; f < state.foodOptions.length; f++) {
      var optVal = state.foodOptions[f];
      var opt = document.createElement("option");
      opt.value = optVal;
      opt.textContent = "Food: " + optVal;
      if ((member.food_preference || "Unset") === optVal) {
        opt.selected = true;
      }
      foodSelect.appendChild(opt);
    }

    foodSelect.addEventListener("change", function () {
      updateFoodPreference(member.id, foodSelect.value, foodSelect, member.food_preference || "Unset");
    });
    tile.appendChild(foodSelect);

    var toggles = document.createElement("div");
    toggles.className = "member-toggles";

    for (var i = 0; i < state.checklistItems.length; i++) {
      (function (item) {
        var isOn = getFlagValue(member, item.key);
        var btn = document.createElement("button");
        btn.type = "button";
        var variant =
          item.type === "checkin"
            ? "toggle-checkin"
            : item.type === "id"
              ? "toggle-id"
              : "toggle-extra";
        btn.className = "toggle-btn " + variant + (isOn ? " is-on" : "");
        btn.setAttribute("aria-pressed", isOn ? "true" : "false");

        var indicator = document.createElement("span");
        indicator.className = "toggle-indicator";
        indicator.setAttribute("aria-hidden", "true");
        indicator.textContent = isOn ? "\u2713" : "";

        var label = document.createElement("span");
        label.textContent = item.label;

        btn.appendChild(indicator);
        btn.appendChild(label);

        btn.addEventListener("click", function () {
          toggleMemberFlag(member.id, item.key, !isOn, btn);
        });

        toggles.appendChild(btn);
      })(state.checklistItems[i]);
    }
    tile.appendChild(toggles);

    var noteArea = document.createElement("div");
    noteArea.className = "member-note-area";

    if (state.editingNoteId === member.id) {
      var noteForm = document.createElement("form");
      noteForm.className = "inline-note-editor";

      var noteInput = document.createElement("input");
      noteInput.type = "text";
      noteInput.className = "text-input inline-note-input";
      noteInput.maxLength = 1000;
      noteInput.value = member.notes || "";
      noteInput.placeholder = "Add note…";
      noteInput.setAttribute("data-note-input-id", String(member.id));

      var saveBtn = document.createElement("button");
      saveBtn.type = "submit";
      saveBtn.className = "btn btn-accent btn-sm";
      saveBtn.textContent = "Save";

      var cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-outline btn-sm";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", function () {
        state.editingNoteId = null;
        renderMembers();
      });

      noteForm.addEventListener("submit", function (evt) {
        evt.preventDefault();
        saveMemberNote(member.id, noteInput.value, saveBtn);
      });

      noteInput.addEventListener("keydown", function (evt) {
        if (evt.key === "Escape") {
          state.editingNoteId = null;
          renderMembers();
        }
      });

      noteForm.appendChild(noteInput);
      noteForm.appendChild(saveBtn);
      noteForm.appendChild(cancelBtn);
      noteArea.appendChild(noteForm);
    } else {
      var noteBar = document.createElement("div");
      noteBar.className = "member-note-bar";

      if (member.notes) {
        var noteText = document.createElement("span");
        noteText.className = "member-note-text";
        noteText.textContent = member.notes;
        noteBar.appendChild(noteText);
      }

      var noteBtn = document.createElement("button");
      noteBtn.type = "button";
      noteBtn.className = "btn btn-ghost btn-sm";
      noteBtn.textContent = member.notes ? "Edit" : "+ Note";
      noteBtn.addEventListener("click", function () {
        state.editingNoteId = member.id;
        renderMembers();
        var activeInput = gridEl.querySelector('[data-note-input-id="' + member.id + '"]');
        if (activeInput) {
          activeInput.focus();
          activeInput.setSelectionRange(activeInput.value.length, activeInput.value.length);
        }
      });

      noteBar.appendChild(noteBtn);
      noteArea.appendChild(noteBar);
    }

    tile.appendChild(noteArea);
    return tile;
  }

  function renderMembers() {
    gridEl.innerHTML = "";
    var frag = document.createDocumentFragment();
    for (var i = 0; i < state.team.members.length; i++) {
      frag.appendChild(buildMemberTile(state.team.members[i]));
    }
    gridEl.appendChild(frag);
    renderTeamStats(state.team.stats);
  }

  function toggleMemberFlag(memberId, flagKey, targetValue, buttonEl) {
    clearBanner();
    buttonEl.disabled = true;

    fetch("/api/attendees/" + memberId + "/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ flag: flagKey, value: targetValue }),
    })
      .then(function (res) {
        if (res.status === 401) throw { auth: true, message: "Your Voulunteersession expired." };
        return res.json().then(function (data) {
          if (!res.ok) throw { message: data.error || "Failed to update status." };
          return data;
        });
      })
      .then(function (data) {
        upsertMember(data.attendee);
        if (data.team_stats) state.team.stats = data.team_stats;
        renderMembers();
      })
      .catch(function (err) {
        buttonEl.disabled = false;
        showBanner(
          (err && err.message) || "Network error: status not saved. Please retry.",
          Boolean(err && err.auth)
        );
      });
  }

  function updateFoodPreference(memberId, newValue, selectEl, previousValue) {
    clearBanner();
    selectEl.disabled = true;

    fetch("/api/attendees/" + memberId + "/food", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ food_preference: newValue }),
    })
      .then(function (res) {
        if (res.status === 401) throw { auth: true, message: "Your Voulunteersession expired." };
        return res.json().then(function (data) {
          if (!res.ok) throw { message: data.error || "Failed to save food preference." };
          return data;
        });
      })
      .then(function (data) {
        selectEl.disabled = false;
        upsertMember(data.attendee);
        if (data.team_stats) renderTeamStats(data.team_stats);
      })
      .catch(function (err) {
        selectEl.disabled = false;
        selectEl.value = previousValue;
        showBanner(
          (err && err.message) || "Network error: food preference was not saved.",
          Boolean(err && err.auth)
        );
      });
  }

  function saveMemberNote(memberId, noteText, submitBtn) {
    clearBanner();
    submitBtn.disabled = true;

    fetch("/api/attendees/" + memberId + "/note", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notes: noteText }),
    })
      .then(function (res) {
        if (res.status === 401) throw { auth: true, message: "Your Voulunteersession expired." };
        return res.json().then(function (data) {
          if (!res.ok) throw { message: data.error || "Failed to save note." };
          return data;
        });
      })
      .then(function (data) {
        upsertMember(data.attendee);
        state.editingNoteId = null;
        renderMembers();
      })
      .catch(function (err) {
        submitBtn.disabled = false;
        showBanner(
          (err && err.message) || "Network error: note was not saved.",
          Boolean(err && err.auth)
        );
      });
  }

  renameBtn.addEventListener("click", function () {
    titleRowEl.classList.add("hidden");
    renameFormEl.classList.remove("hidden");
    renameInputEl.value = state.team.team_name;
    renameInputEl.focus();
    renameInputEl.select();
  });

  cancelRenameBtn.addEventListener("click", function () {
    renameFormEl.classList.add("hidden");
    titleRowEl.classList.remove("hidden");
  });

  renameFormEl.addEventListener("submit", function (evt) {
    evt.preventDefault();
    clearBanner();
    var newName = renameInputEl.value.trim();
    if (!newName) return;
    saveRenameBtn.disabled = true;

    fetch("/api/teams/" + state.team.id + "/rename", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ team_name: newName }),
    })
      .then(function (res) {
        if (res.status === 401) throw { auth: true, message: "Your Voulunteersession expired." };
        return res.json().then(function (data) {
          if (!res.ok) throw { message: data.error || "Failed to rename team." };
          return data;
        });
      })
      .then(function (data) {
        saveRenameBtn.disabled = false;
        state.team = data.team;
        titleHeadingEl.textContent = data.team.team_name;
        document.title = data.team.team_name;
        renameFormEl.classList.add("hidden");
        titleRowEl.classList.remove("hidden");
      })
      .catch(function (err) {
        saveRenameBtn.disabled = false;
        showBanner((err && err.message) || "Failed to rename team.", Boolean(err && err.auth));
      });
  });

  function openMemberModal() {
    memberErrorEl.classList.add("hidden");
    memberFormEl.reset();
    var checkedInBox = memberFormEl.querySelector('input[name="checked_in"]');
    if (checkedInBox) checkedInBox.checked = true;
    memberModalEl.classList.remove("hidden");
    memberNameEl.focus();
  }

  function closeMemberModal() {
    memberModalEl.classList.add("hidden");
  }

  openMemberBtn.addEventListener("click", openMemberModal);
  closeMemberBtn.addEventListener("click", closeMemberModal);
  cancelMemberBtn.addEventListener("click", closeMemberModal);
  memberModalEl.addEventListener("click", function (evt) {
    if (evt.target === memberModalEl) closeMemberModal();
  });

  memberFormEl.addEventListener("submit", function (evt) {
    evt.preventDefault();
    memberErrorEl.classList.add("hidden");
    submitMemberBtn.disabled = true;

    var idBox = memberFormEl.querySelector('input[name="id_verified"]');
    var inBox = memberFormEl.querySelector('input[name="checked_in"]');

    fetch("/api/teams/" + state.team.id + "/members", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: memberFormEl.elements.full_name.value.trim(),
        role: memberFormEl.elements.role.value,
        food_preference: memberFormEl.elements.food_preference.value,
        id_verified: Boolean(idBox && idBox.checked),
        checked_in: Boolean(inBox && inBox.checked),
        notes: memberFormEl.elements.notes.value.trim(),
      }),
    })
      .then(function (res) {
        if (res.status === 401) throw { auth: true, message: "Your Voulunteersession expired." };
        return res.json().then(function (data) {
          if (!res.ok) throw { message: data.error || "Could not add member." };
          return data;
        });
      })
      .then(function (data) {
        submitMemberBtn.disabled = false;
        state.team = data.team;
        renderMembers();
        closeMemberModal();
      })
      .catch(function (err) {
        submitMemberBtn.disabled = false;
        memberErrorEl.textContent = (err && err.message) || "Failed to add member.";
        memberErrorEl.classList.remove("hidden");
      });
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape" && !memberModalEl.classList.contains("hidden")) {
      closeMemberModal();
    }
  });

  renderMembers();
})();
