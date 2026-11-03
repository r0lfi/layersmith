"""Strict Air-Gap Mode: internal networks allowed, the internet denied.

The pieces, each usable on its own:

  policy      LayerSmith's own air-gap settings (environment + Settings page)
  components  verified offline settings of every component LayerSmith ships
  guard       refuses LayerSmith's own outbound calls to external hosts
  images      base images from the internal registry or local storage only
  buildprep   Containerfile rewrite (internal mirrors) and external-URL preflight
  firewall    the host's nftables ruleset: default-deny egress, internal allow-list
  k8s         the same model as Kubernetes NetworkPolicy
  validation  the Air-Gap Validation report: schema, verdict, summary
"""
