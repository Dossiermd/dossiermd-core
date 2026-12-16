package com.dossiermd.ui

import com.dossiermd.data.UsageOut

/** Seat-derived unit capabilities — "is this effectively a one-person unit?".
 *
 *  Drives the solo declutter: a unit whose plan allows only 1 tracked person / 1 login
 *  (and which actually holds no more — downgrade never deletes, so a family that shrank
 *  its plan keeps every surface while extra people/logins exist) hides the surfaces that
 *  only make sense with more: the People list/tree ("My profile" instead), add-person
 *  CTAs, and login-invite affordances. Data-aware on purpose: gate on capability AND
 *  current contents, never hide existing people. Usage rides the session
 *  ([com.dossiermd.data.Session.usage], loaded resiliently in loadSession) — when it
 *  failed to load (offline, viewer) both predicates return false, so an error never
 *  hides a surface.
 *
 *  Cross-platform twin: web/src/lib/capabilities.ts ↔ iOS UI/Capabilities.swift — keep
 *  the predicates identical.
 */

/** Only 1 tracked person allowed AND present — People management is meaningless. */
fun soloMembers(u: UsageOut?): Boolean = u != null && u.member_seats == 1 && u.members_used <= 1

/** Only 1 login allowed AND present — invite/give-login-access affordances are dead ends. */
fun soloUsers(u: UsageOut?): Boolean = u != null && u.user_seats == 1 && u.users_used <= 1
