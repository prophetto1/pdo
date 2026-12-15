# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 34af31ca6fb2d93f83b58c8c16f0f7bda2ffabea
# original path: agent/proxy_sources/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Egress proxy integrations.

Currently ships an iron-proxy (ironsh/iron-proxy) wrapper that intercepts
outbound traffic from remote terminal sandboxes and swaps proxy tokens
for real upstream credentials at the network edge.

Design notes live in :mod:`agent.proxy_sources.iron_proxy`.
"""
