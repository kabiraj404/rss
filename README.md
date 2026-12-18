# Personal RSS Reader


🔗 **Live**: [https://kabiraj404.github.io/rss](https://kabiraj404.github.io/rss)
<br>

Date: 2026/11/10 --- Some of the feeds were not showing, so used copilot to fit it.  

Date: 2026/10/10 --- It is working fine, so updaing few of the websites that I follow. 

Date: 2025/10/10. --- Still working on it. After desperate attempt to clone multiple github based RSS, finally this seems working. 
After trying to customize six different similar RSS reade, this seems working. 
I loved his style [pesarkhobeeee.github.io/rss](https://pesarkhobeee.github.io/rss/) 

## Separate work feeds

The personal reader uses `feeds.opml` and is published at the site root. Work
feeds are generated independently from `work_feed.opml` and published under
`/work/`. Their articles, categories, and RSS exports are kept in that folder,
so they do not appear in the personal reader.

Add or remove work subscriptions in `work_feed.opml`. The work reader has its
own settings in `config.work.json`. To build both readers locally, run:

```sh
make build
```

The deployed readers link to one another; the work reader is available at
`https://kabiraj404.github.io/rss/work/`.

