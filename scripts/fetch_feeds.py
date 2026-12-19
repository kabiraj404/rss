#!/usr/bin/env python3
"""
lovelyRSS - Personal GitHub-based RSS hub
Fetch and process RSS feeds from OPML file
"""

import argparse
import calendar
import json
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

import feedparser
from jinja2 import Environment, FileSystemLoader

from utils import (
    clean_html,
    fetch_with_retry,
    format_date,
    format_relative_time,
    get_current_timestamp,
    get_favicon_url,
    get_readable_timestamp,
    safe_get_text,
    truncate_text,
    validate_url,
)

import toml


class RSSHub:
    """Main RSS hub processor."""

    @staticmethod
    def normalize_feed_url(url: str) -> str:
        """Normalize feed URLs so equivalent slash variants share one key."""
        parts = urlsplit(url.strip())
        normalized_path = "/" + parts.path.lstrip("/")
        if parts.path.endswith("/") and normalized_path != "/":
            normalized_path = normalized_path.rstrip("/") + "/"
        return urlunsplit(
            (parts.scheme, parts.netloc, normalized_path, parts.query, parts.fragment)
        )

    def __init__(
        self,
        opml_file: str = "feeds.opml",
        config_file: str = "config.json",
        last_run_file: str = "last_run.json",
        output_dir: str = ".",
    ):
        # Determine which OPML file to use
        if os.path.exists(opml_file):
            self.opml_file = opml_file
        else:
            self.opml_file = "rss.opml.template"
            print(f"⚠️  {opml_file} not found, using {self.opml_file} as a fallback.")

        # Load configuration
        if os.path.exists(config_file):
            with open(config_file, "r", encoding="utf-8") as f:
                self.config = json.load(f)
        else:
            with open("config.json.template", "r", encoding="utf-8") as f:
                self.config = json.load(f)
            print(
                f"⚠️  {config_file} not found, using config.json.template as a fallback."
            )

        # Load version from pyproject.toml
        pyproject_path = Path(__file__).parent.parent / "pyproject.toml"
        with open(pyproject_path, "r") as f:
            pyproject = toml.load(f)
            self.version = pyproject["project"]["version"]

        self.last_run_file = last_run_file
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.feeds = []
        self.all_entries = []
        self.feeds_with_updates = []

        # Setup Jinja2 environment
        template_dir = Path(__file__).parent.parent / "templates"
        self.jinja_env = Environment(
            loader=FileSystemLoader(template_dir), autoescape=True
        )

    def _output_file(self, key: str) -> str:
        return str(self.output_dir / self.config["output_files"][key])

    def parse_opml(self) -> List[Dict[str, str]]:
        """
        Parse OPML file and extract RSS feed URLs.

        Returns:
            List of feed dictionaries with title and url
        """
        feeds = []

        if not os.path.exists(self.opml_file):
            print(f"❌ Error: {self.opml_file} not found")
            return feeds

        try:
            with open(self.opml_file, "r", encoding="utf-8") as f:
                content = f.read()

            root = ET.fromstring(content)

            # Include all outline elements that have either RSS (xmlUrl)
            # or a website URL (htmlUrl) so non-RSS sources are still listed.
            for outline in root.findall(".//outline"):
                feed_url = (outline.get("xmlUrl") or "").strip()
                html_url = (outline.get("htmlUrl") or "").strip()
                title = outline.get("title") or outline.get("text", "Unknown Feed")
                category = outline.get("category", "")

                valid_feed_url = (
                    self.normalize_feed_url(feed_url)
                    if feed_url and validate_url(feed_url)
                    else ""
                )
                valid_html_url = html_url if html_url and validate_url(html_url) else ""

                if feed_url and not valid_feed_url:
                    print(f"⚠️  Invalid RSS URL for {title}: {feed_url}")
                if html_url and not valid_html_url:
                    print(f"⚠️  Invalid website URL for {title}: {html_url}")

                if valid_feed_url or valid_html_url:
                    feeds.append(
                        {
                            "title": title.strip(),
                            "url": valid_feed_url or valid_html_url,
                            "rss_url": valid_feed_url,
                            "html_url": valid_html_url,
                            "category": category.strip(),
                        }
                    )
                else:
                    print(f"⚠️  Skipping {title}: no valid xmlUrl/htmlUrl found")

        except ET.ParseError as e:
            print(f"❌ Error parsing OPML: {e}")
        except Exception as e:
            print(f"❌ Error reading OPML file: {e}")

        return feeds

    def fetch_feed(
        self, feed_info: Dict[str, str]
    ) -> Optional[feedparser.FeedParserDict]:
        """
        Fetch and parse a single RSS feed.

        Args:
            feed_info: Dictionary with feed information

        Returns:
            Parsed feed data or None if failed
        """
        feed_url = feed_info.get("rss_url") or ""

        if not feed_url:
            print(f"ℹ️  No RSS URL for {feed_info['title']}, listing website only")
            return None

        print(f"📡 Fetching: {feed_info['title']}")

        response = fetch_with_retry(feed_url)
        if not response:
            return None

        try:
            parsed = feedparser.parse(response.content)

            if parsed.bozo and parsed.bozo_exception:
                print(f"⚠️  Feed {feed_url} has parsing issues: {parsed.bozo_exception}")

            if not parsed.entries:
                print(f"⚠️  No entries found in {feed_url}")

            return parsed

        except Exception as e:
            print(f"❌ Error parsing feed {feed_url}: {e}")
            return None

    def process_feeds(self):
        """Process all feeds and collect entries."""
        self.feeds = self.parse_opml()

        if not self.feeds:
            print("❌ No valid feeds found in OPML file")
            sys.exit(1)

        print(f"📚 Found {len(self.feeds)} feeds")

        for feed_info in self.feeds:
            parsed_feed = self.fetch_feed(feed_info)

            feed_link = ""
            feed_description = ""
            feed_updated = ""
            feed_updated_parsed = None
            feed_language = "en"
            feed_entries = []

            if parsed_feed:
                feed_link = safe_get_text(parsed_feed.feed, "link")
                feed_description = safe_get_text(parsed_feed.feed, "description")
                feed_updated = safe_get_text(parsed_feed.feed, "updated")
                feed_updated_parsed = parsed_feed.feed.get("updated_parsed")
                feed_language = safe_get_text(parsed_feed.feed, "language", "en")
                feed_entries = parsed_feed.entries or []

                # Atom feeds commonly expose only updated/updated_parsed for
                # entries. Normalize that equivalent publication date so all
                # output formats can sort and display those entries.
                for entry in feed_entries:
                    if not entry.get("published") and entry.get("updated"):
                        entry["published"] = entry["updated"]
                    if (
                        not entry.get("published_parsed")
                        and entry.get("updated_parsed")
                    ):
                        entry["published_parsed"] = entry["updated_parsed"]
                    if not entry.get("published") and feed_updated:
                        entry["published"] = feed_updated
                    if (
                        not entry.get("published_parsed")
                        and feed_updated_parsed
                    ):
                        entry["published_parsed"] = feed_updated_parsed

            if not feed_link:
                feed_link = feed_info.get("html_url") or feed_info.get("rss_url") or ""

            favicon_url = get_favicon_url(
                feed_info.get("rss_url") or feed_info["url"],
                feed_link,
            )

            for entry in feed_entries:
                # Add feed metadata to each entry
                entry["feed_title"] = feed_info["title"]
                entry["feed_url"] = feed_info["url"]
                entry["feed_category"] = feed_info.get("category", "")
                entry["feed_favicon_url"] = favicon_url

            self.all_entries.extend(feed_entries)

            # Find the most recent entry date for this feed
            latest_entry_date = None
            latest_entry_parsed = None
            if feed_entries:
                sorted_entries = sorted(
                    feed_entries,
                    key=lambda x: x.get("published_parsed") or (0,),
                    reverse=True,
                )
                if sorted_entries:
                    latest_entry = sorted_entries[0]
                    latest_entry_date = safe_get_text(latest_entry, "published")
                    latest_entry_parsed = latest_entry.get("published_parsed")

            feed_meta = {
                "title": feed_info["title"],
                "url": feed_info["url"],
                "rss_url": feed_info.get("rss_url", ""),
                "html_url": feed_info.get("html_url", ""),
                "category": feed_info.get("category", ""),
                "link": feed_link,
                "description": feed_description,
                "updated": feed_updated,
                "updated_parsed": feed_updated_parsed,
                "latest_post_date": latest_entry_date,
                "latest_post_parsed": latest_entry_parsed,
                "entry_count": len(feed_entries),
                "language": feed_language,
                "favicon_url": favicon_url,
                "has_rss": bool(feed_info.get("rss_url")),
            }
            self.feeds_with_updates.append(feed_meta)

        if not self.all_entries:
            print("⚠️  No entries found in feeds. Generating site with feed links only.")

        print(f"📰 Total entries collected: {len(self.all_entries)}")

    def generate_latest_rss(self):
        """Generate merged RSS file with latest entries."""
        output_file = self._output_file("rss")
        max_entries = self.config["max_entries"]["rss"]

        # Sort entries by publication date (newest first)
        sorted_entries = sorted(
            self.all_entries,
            key=lambda x: x.get("published_parsed") or (0,),
            reverse=True,
        )

        latest_entries = sorted_entries[:max_entries]

        # Create RSS XML
        rss = ET.Element("rss", version="2.0")
        rss.set("xmlns:atom", "http://www.w3.org/2005/Atom")

        channel = ET.SubElement(rss, "channel")

        ET.SubElement(channel, "title").text = self.config["site_title"]
        ET.SubElement(channel, "description").text = self.config["site_description"]
        ET.SubElement(channel, "link").text = self.config["site_link"]
        ET.SubElement(channel, "lastBuildDate").text = get_readable_timestamp()
        ET.SubElement(channel, "generator").text = self.config["generator"]

        # Add atom:link for self-reference
        atom_link = ET.SubElement(channel, "{http://www.w3.org/2005/Atom}link")
        atom_link.set("href", f"./{Path(output_file).name}")
        atom_link.set("rel", "self")
        atom_link.set("type", "application/rss+xml")

        for entry in latest_entries:
            item = ET.SubElement(channel, "item")
            ET.SubElement(item, "title").text = safe_get_text(
                entry, "title", "No Title"
            )
            ET.SubElement(item, "link").text = safe_get_text(entry, "link")
            ET.SubElement(item, "description").text = clean_html(
                safe_get_text(entry, "summary")
            )

            if entry.get("published"):
                ET.SubElement(item, "pubDate").text = entry["published"]

            # Add GUID
            guid = ET.SubElement(item, "guid")
            guid.text = safe_get_text(entry, "link") or safe_get_text(
                entry, "id", "no-guid"
            )
            guid.set("isPermaLink", "true" if entry.get("link") else "false")

            # Add source feed info
            source = ET.SubElement(item, "source")
            source.text = entry.get("feed_title", "Unknown Feed")
            source.set("url", entry.get("feed_url", ""))

        # Write to file
        tree = ET.ElementTree(rss)
        ET.indent(tree, space="  ", level=0)
        tree.write(output_file, encoding="utf-8", xml_declaration=True)
        print(f"✅ Generated {output_file} with {len(latest_entries)} entries")

    def generate_latest_feeds(self):
        """Generate RSS 2.0 XML file with feeds sorted by recent updates."""
        output_file = self._output_file("feeds")

        # Sort feeds by latest post date (more reliable than feed updated field)
        sorted_feeds = sorted(
            self.feeds_with_updates,
            key=lambda x: x.get("latest_post_parsed")
            or x.get("updated_parsed")
            or (0,),
            reverse=True,
        )

        # Create RSS 2.0 XML structure
        rss_root = ET.Element("rss")
        rss_root.set("version", "2.0")
        rss_root.set("xmlns:atom", "http://www.w3.org/2005/Atom")

        channel = ET.SubElement(rss_root, "channel")

        # Channel metadata
        ET.SubElement(channel, "title").text = "LovelyRSS - Subscribed Feeds"
        ET.SubElement(
            channel, "description"
        ).text = f"List of {len(sorted_feeds)} RSS feeds subscribed to in LovelyRSS, sorted by latest updates"
        ET.SubElement(
            channel, "link"
        ).text = "https://github.com/pesarkhobeee/lovelyRSS"
        ET.SubElement(channel, "lastBuildDate").text = get_current_timestamp()
        ET.SubElement(channel, "generator").text = "LovelyRSS"
        ET.SubElement(channel, "language").text = "en"

        # Add atom:link for self-reference
        atom_link = ET.SubElement(channel, "atom:link")
        atom_link.set("href", Path(output_file).name)
        atom_link.set("rel", "self")
        atom_link.set("type", "application/rss+xml")

        # Add each feed as an RSS item
        for feed in sorted_feeds:
            item = ET.SubElement(channel, "item")

            # Required RSS item elements
            ET.SubElement(item, "title").text = feed.get("title", "Unknown Feed")
            ET.SubElement(item, "link").text = feed.get("link", "")
            ET.SubElement(item, "description").text = (
                f"RSS Feed: {feed.get('description', 'No description')} | "
                f"Category: {feed.get('category', 'Uncategorized')} | "
                f"Posts: {feed.get('entry_count', 0)} | "
                f"Language: {feed.get('language', 'en')}"
            )

            # Optional elements
            ET.SubElement(item, "pubDate").text = feed.get("updated", "")
            ET.SubElement(item, "guid").text = feed.get("url", "")

            # Custom elements for feed metadata
            ET.SubElement(item, "category").text = feed.get("category", "Uncategorized")

        # Write to file
        tree = ET.ElementTree(rss_root)
        ET.indent(tree, space="  ", level=0)
        tree.write(output_file, encoding="utf-8", xml_declaration=True)
        print(f"✅ Generated RSS 2.0 {output_file} with {len(sorted_feeds)} feeds")

    def generate_site_data(self) -> dict:
        """Generate a dictionary with all data needed for the HTML page."""

        import time
        from datetime import datetime, timedelta, timezone
        from dateutil import parser

        def serialize_parsed_time(parsed_time):
            if not parsed_time:
                return None
            return datetime.fromtimestamp(
                calendar.timegm(parsed_time), timezone.utc
            ).isoformat()

        def entry_datetime(entry):
            parsed_time = entry.get("published_parsed")
            if parsed_time:
                return datetime.fromtimestamp(
                    calendar.timegm(parsed_time), timezone.utc
                )

            published = entry.get("published") or entry.get("updated")
            if published:
                try:
                    parsed_date = parser.parse(published)
                    if parsed_date.tzinfo is None:
                        parsed_date = parsed_date.replace(tzinfo=timezone.utc)
                    return parsed_date.astimezone(timezone.utc)
                except (TypeError, ValueError, OverflowError):
                    pass
            return None

        first_included_day = datetime.now(timezone.utc).date() - timedelta(days=2)
        entries_by_day_and_category = {}
        sorted_entries = sorted(
            self.all_entries,
            key=lambda entry: (
                entry_datetime(entry).timestamp()
                if entry_datetime(entry)
                else float("-inf")
            ),
            reverse=True,
        )
        included_sources = set()
        for entry in sorted_entries:
            entry_date = entry_datetime(entry)
            if not entry_date or entry_date.date() < first_included_day:
                continue
            source_key = (
                entry.get("feed_url")
                or entry.get("link")
                or entry.get("title")
            )
            if source_key in included_sources:
                continue
            included_sources.add(source_key)
            day = entry_date.date().isoformat()
            category = entry.get("feed_category") or "Uncategorized"
            entries_by_day_and_category.setdefault(day, {}).setdefault(
                category, []
            ).append(entry)

        latest_entries = []
        latest_entries_by_day = {}
        for day in sorted(
            entries_by_day_and_category,
            key=lambda value: value if value != "Unknown date" else "",
            reverse=True,
        ):
            latest_entries_by_day[day] = {}
            for category in sorted(entries_by_day_and_category[day]):
                selected_entries = entries_by_day_and_category[day][category][:10]
                serialized_entries = []
                for entry in selected_entries:
                    entry_copy = entry.copy()
                    entry_copy["published_parsed"] = serialize_parsed_time(
                        entry.get("published_parsed")
                    )
                    serialized_entries.append(entry_copy)
                latest_entries_by_day[day][category] = serialized_entries
                latest_entries.extend(serialized_entries)

        # Sort feeds by update time (using latest post date)
        sorted_feeds = sorted(
            self.feeds_with_updates,
            key=lambda x: x.get("latest_post_parsed")
            or x.get("updated_parsed")
            or (0,),
            reverse=True,
        )

        # Mark feeds with recent updates (last 24 hours)
        now = datetime.now(timezone.utc)
        one_day_ago = now.timestamp() - (24 * 60 * 60)

        feeds_data = []
        for feed in sorted_feeds:
            feed_copy = feed.copy()
            has_recent_update = False
            if feed.get("latest_post_parsed"):
                post_timestamp = time.mktime(feed["latest_post_parsed"])
                has_recent_update = post_timestamp > one_day_ago

            feed_copy["latest_post_parsed"] = serialize_parsed_time(
                feed.get("latest_post_parsed")
            )
            feed_copy["updated_parsed"] = serialize_parsed_time(
                feed.get("updated_parsed")
            )
            feed_copy["has_recent_update"] = has_recent_update
            feeds_data.append(feed_copy)

        # Group feeds by category and sort within each category
        categories_data = {}
        for feed in feeds_data:
            category = feed.get("category") or "Uncategorized"
            if category not in categories_data:
                categories_data[category] = []
            categories_data[category].append(feed)

        # Sort feeds within each category by most recent updates
        for category in categories_data:
            categories_data[category] = sorted(
                categories_data[category],
                key=lambda x: x.get("latest_post_parsed")
                or x.get("updated_parsed")
                or "0",
                reverse=True,
            )

        # Group entries by feed URL for easy access
        entries_by_feed_data = {}
        for entry in self.all_entries:
            feed_url = entry.get("feed_url")
            if feed_url not in entries_by_feed_data:
                entries_by_feed_data[feed_url] = []

            entry_copy = entry.copy()
            entry_copy["published_parsed"] = serialize_parsed_time(
                entry.get("published_parsed")
            )
            entries_by_feed_data[feed_url].append(entry_copy)

        # Sort entries within each feed and apply the configured HTML limit
        for feed_url in entries_by_feed_data:
            entries_by_feed_data[feed_url] = sorted(
                entries_by_feed_data[feed_url],
                key=lambda x: x.get("published_parsed") or "0",
                reverse=True,
            )[: self.config["max_entries"]["html"]]

        # Prepare template data
        site_link = self.config.get("site_link", "")
        opml_export_url = ""
        if "github.com" in site_link:
            opml_export_url = (
                site_link.replace("github.com", "raw.githubusercontent.com")
                + "/main/feeds.opml"
            )

        data = {
            "title": self.config["site_title"],
            "description": self.config["site_description"],
            "latest_entries": latest_entries,
            "latest_entries_by_day": latest_entries_by_day,
            "feeds": feeds_data,
            "categories": categories_data,
            "entries_by_feed": entries_by_feed_data,
            "total_feeds": len(sorted_feeds),
            "total_entries": len(self.all_entries),
            "updated_time": get_readable_timestamp(),
            "update_interval_hours": self.config.get("update_interval_hours", 6),
            "version": self.version,
            "opml_export_url": opml_export_url,
            "ui_settings": self.config.get("ui_settings", {"horizontal_menu": True}),
            "asset_prefix": (
                Path(
                    os.path.relpath(
                        (Path(__file__).parent.parent / "static").resolve(),
                        start=self.output_dir.resolve(),
                    )
                )
                .as_posix()
                .rstrip("/")
                + "/"
            ),
            "other_reader": self.config.get("other_reader"),
        }

        return data

    def generate_html(self, site_data: dict):
        """Generate HTML page."""
        output_file = self._output_file("html")

        # Render template
        template = self.jinja_env.get_template("index.html")
        html_content = template.render(site_data=site_data)

        # Write to file
        with open(output_file, "w", encoding="utf-8") as f:
            f.write(html_content)

        print(f"✅ Generated {output_file}")


def main(argv=None):
    """Main function to process all feeds."""
    parser = argparse.ArgumentParser(description="Generate a static RSS reader.")
    parser.add_argument("--opml", default="feeds.opml", help="OPML input file")
    parser.add_argument(
        "--config", default="config.json", help="JSON configuration file"
    )
    parser.add_argument(
        "--output-dir", default=".", help="Directory for generated files"
    )
    parser.add_argument(
        "--last-run-file", default="last_run.json", help="Feed state file"
    )
    args = parser.parse_args(argv)

    print("Personal RSS Hub")
    print("=" * 40)

    # Initialize RSS hub
    hub = RSSHub(
        opml_file=args.opml,
        config_file=args.config,
        last_run_file=args.last_run_file,
        output_dir=args.output_dir,
    )

    # Process all feeds
    hub.process_feeds()

    # Generate all output formats
    print("\n📄 Generating output files...")
    hub.generate_latest_rss()
    hub.generate_latest_feeds()
    site_data = hub.generate_site_data()
    hub.generate_html(site_data)

    print("\n🎉 All files generated successfully!")
    print(
        f"📊 Summary: {len(hub.feeds_with_updates)} feeds, {len(hub.all_entries)} total entries"
    )


if __name__ == "__main__":
    main()
