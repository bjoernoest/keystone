# Project brief: Atlas inventory service

Atlas tracks parts, suppliers and the assemblies that use them. We need a database for it.

Requirements:

1. **Self-hosted.** Atlas runs in our own Kubernetes cluster. No managed cloud service.
2. **Open-source license.** Legal only approves OSI-approved licenses (Apache-2.0, MIT, BSD, MPL).
3. **Budget.** At most 2,000 EUR per month for licenses and support.
4. **Graph queries.** "Which assemblies are affected if supplier X fails?" must be a single query, up to 6 hops.
5. **API.** Data is exposed to other teams through a GraphQL API.
