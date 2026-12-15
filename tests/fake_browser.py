#!/usr/bin/env python3
"""Stands in for the user's browser: opens the authorisation URL and follows redirects (to Ryoser's loopback)."""
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=10).read()
