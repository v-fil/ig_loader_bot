from . import fb, ig, threads, tiktok, x, yt
from .base import Provider, Registry, RegistryItem, get_provider_by_url

__all__ = [
    'registry', 'Provider', 'get_provider_by_url'
]


registry = Registry(
    items={
        Provider.instagram: RegistryItem(
            strategies=[
                # ig.InstaloaderStrategy(),  # not working right now (broken doc_id) - see note below
                ig.FastDLSessionStrategy(),
                # Independent backends, so they survive a fastdown.to outage.
                ig.DownloadgramStrategy(),
                # 20 downloads per hour per IP, so not first; reaches the most posts.
                ig.IndownStrategy(),
                # Anonymous, but from this host's IP: behind the third-party
                # sites so that a fastdown.to outage doesn't get us rate-limited.
                ig.IgYtDlpStrategy(),
                # Same backend as FastDLSessionStrategy and starts a browser.
                ig.FastDLPlaywrightStrategy(),
                # Temporary stand-in: IG's api/v1 media-info endpoint. We use it
                # because InstaloaderStrategy is disabled above - instaloader's
                # pinned GraphQL doc_id is currently rejected by Instagram (the
                # response comes back as {"data": null}). When instaloader ships a
                # working doc_id, re-enable InstaloaderStrategy and drop this one.
                # Last because it depends on tmp/ig.session staying valid; an
                # expired session makes it 401 on every link. Also keep it last
                # to keep traffic on that account low: Instagram has already
                # warned it may be banned for automated use.
                ig.IgMediaInfoStrategy(),
            ],
            extract_id=ig.extract_id,
            preprocess_url=ig.preprocess_url,
        ),
        Provider.twitter: RegistryItem(
            strategies=[
                x.FxTwitterStrategy(),
                # Rate-limited to one tweet per ~10 s.
                x.SssxStrategy(),
                # Videos only, and slower (it downloads the file server-side).
                x.XDownloaderStrategy(),
            ],
            extract_id=x.extract_id,
        ),
        Provider.tiktok: RegistryItem(
            strategies=[
                tiktok.SsstikSessionStrategy(),
                # snaptik.pro rejects every URL with "There was a problem with
                # the URL you submitted" as of 2026-08-03 (the known-good
                # fixture URL included), so it is only a fallback now - kept in
                # case they come back.
                tiktok.SnaptikSessionStrategy(),
            ],
            extract_id=tiktok.extract_id,
            preprocess_url=tiktok.preprocess_url,
        ),
        Provider.threads: RegistryItem(
            strategies=[threads.ThreadsStrategy()],
            extract_id=threads.extract_id,
            preprocess_url=threads.preprocess_url,
        ),
        Provider.youtube: RegistryItem(
            # pytubefix needs an OAuth token flow that keeps breaking; kept
            # around but disabled.
            strategies=[yt.YtShortsDlStrategy()],
            extract_id=yt.extract_id,
        ),
        Provider.facebook: RegistryItem(
            strategies=[fb.YtDlpStrategy()],
            extract_id=fb.extract_id,
            preprocess_url=fb.preprocess_url,
        ),
    }
)
