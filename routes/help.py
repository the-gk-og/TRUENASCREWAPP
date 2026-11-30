"""
routes/help.py
==============
The ShowWise help wiki: plain-language pages for crew on how to use each part of the app.

  /help           every topic, grouped, with a search box
  /help/<slug>    one topic (templates/help/topics/<slug>.html)

To add a page: write templates/help/topics/<slug>.html and add a Topic to SECTIONS below.
Topic pages are ordinary Jinja, so they can link into the app with url_for().
"""

from collections import namedtuple

from flask import Blueprint, abort, render_template, request
from flask_login import login_required

from decorators import crew_required

help_bp = Blueprint('help', __name__)

# keywords: extra words the search box on /help matches, beyond the title and summary.
Topic = namedtuple('Topic', 'slug title icon summary keywords')

SECTIONS = [
    ('Getting started', [
        Topic('getting-around', 'Getting around ShowWise', 'compass',
              'The dashboard, the menu, the phone tab bar and your settings.',
              'start dashboard menu navigation phone home settings dark mode'),
        Topic('glossary', 'Words we use', 'book-open',
              'What “shift”, “pick list”, “QR label”, “bump-in” and other words in ShowWise mean.',
              'glossary words meaning terms jargon dictionary explain what is'),
    ]),
    ('Events and shows', [
        Topic('events', 'Events', 'ticket',
              'Making an event, extra times like bump-in, repeats, joining, tasks and notes.',
              'create new event show gig repeat recurring duplicate join tasks notes bump-in'),
        Topic('event-templates', 'Event templates', 'clone',
              'Save an event as a starting point, and make next year’s show from it in one go.',
              'template reuse copy repeat next year start from save as template'),
        Topic('schedule', 'The schedule', 'clock',
              'The timeline for the day: doors, sound check, bump-out.',
              'timeline times paste list doors'),
        Topic('running-order', 'Running order: acts and songs', 'list-ol',
              'Acts with their songs, lengths, performers and equipment, and the live clock on the night.',
              'run list set list acts songs bands performers students equipment live clock late drift interval'),
        Topic('show-caller', 'The show caller screen', 'display',
              'A big, simple screen for the side of the stage: what’s on now, what’s next, and if the show is late.',
              'show caller side of stage tablet next act go live running late full screen'),
        Topic('input-list', 'Input list and mic plan', 'microphone',
              'Which mixer channel is which mic, which acts use them, and who has each radio mic.',
              'inputs input list channels mixer sound mic plan radio mics DI stage box'),
        Topic('importing', 'Importing from Excel, CSV or Word', 'file-import',
              'Bring in a schedule or running order you already have in a spreadsheet or Word table.',
              'import spreadsheet excel xlsx csv word docx table template export paste upload drop'),
        Topic('pdfs', 'PDFs, call sheets and attachments', 'file-pdf',
              'Print the whole event or one part, the call sheet, and attaching PDFs or photos.',
              'print pdf call sheet export attach photo gallery'),
        Topic('backstage-calls', 'Backstage calls', 'bullhorn',
              'The call desk for the stage manager and the big-screen display for backstage.',
              'calls half quarter beginners interval stage manager display tv tablet'),
    ]),
    ('Crew and shifts', [
        Topic('shifts', 'Crew and shifts', 'user-clock',
              'Being put on a shift, accepting or turning it down, My schedule and reminders.',
              'shift roster accept decline cant make it my schedule reminder clash availability'),
        Topic('availability-polls', 'Availability polls', 'square-poll-vertical',
              'Answer “which of these dates can you do?”, and (for admins) ask the crew.',
              'poll availability dates yes maybe no who can do ask crew'),
        Topic('shift-swaps', 'Swapping shifts', 'right-left',
              'Offer a shift you can’t do, take someone else’s, and how admins approve swaps.',
              'swap offer claim take give away cover approve'),
        Topic('training', 'Training sign-offs', 'graduation-cap',
              'Skills you are signed off on, what needs renewing, and why a shift might be blocked.',
              'training skills sign off signoff assessor matrix expire renew qualified'),
    ]),
    ('Gear', [
        Topic('scanning', 'Scanning gear out and in', 'qrcode',
              'Use your phone camera to check gear out for an event and back in again.',
              'scan qr barcode check out check in camera label undo offline'),
        Topic('qr-labels', 'Printing QR labels', 'table-cells',
              'Print sticker sheets of QR labels for gear, cables, kits and road cases.',
              'labels stickers print qr avery sheet cable flags label printer'),
        Topic('gear-reservations', 'Gear reservations and double-booking', 'calendar-check',
              'How pick lists hold gear for an event, and what the clash warnings mean.',
              'reserve reservation pick list hold double booking clash warning booked'),
        Topic('cases', 'Kits and road cases', 'suitcase',
              'Pack items into a case so one scan moves the whole kit.',
              'case road case kit flight case pack missing label contents'),
        Topic('fault-reports', 'Reporting a fault', 'triangle-exclamation',
              'Something broken? Report it with photos so it’s taken out of use.',
              'fault broken repair damaged quarantine photo report problem'),
        Topic('consumables', 'Consumables stock', 'boxes-stacked',
              'Tape, batteries, gels and other things counted by quantity, and the shopping list.',
              'consumables stock tape batteries gels lamps shopping list low stock restock count'),
        Topic('scan-station', 'The store-room scan station', 'tablet-screen-button',
              'A shared tablet or PC that can only check gear in and out, with badges and PINs.',
              'kiosk station tablet badge pin pairing store room'),
    ]),
    ('Staying in the loop', [
        Topic('notifications', 'Phone and desktop notifications', 'bell',
              'Get shift reminders and new shifts as notifications on your phone or computer.',
              'push notifications phone desktop alerts reminders'),
        Topic('calendar-feeds', 'Calendar feeds', 'calendar-days',
              'See your shifts in Google Calendar, Apple Calendar or Outlook.',
              'ical ics calendar feed subscribe sync google apple outlook webcal'),
    ]),
]

TOPICS = [t for _, topics in SECTIONS for t in topics]
BY_SLUG = {t.slug: t for t in TOPICS}

# Shown in the Help box on the dashboard (the home page): the questions crew ask most.
FEATURED = ('getting-around', 'scanning', 'shift-swaps', 'running-order', 'importing')


@help_bp.app_context_processor
def _help_links():
    return {'help_featured': lambda: [BY_SLUG[s] for s in FEATURED]}


@help_bp.route('/help')
@login_required
@crew_required
def index():
    return render_template('help/index.html', sections=SECTIONS, q=(request.args.get('q') or '')[:100])


@help_bp.route('/help/<slug>')
@login_required
@crew_required
def topic(slug):
    t = BY_SLUG.get(slug)
    if not t:
        abort(404)
    i = TOPICS.index(t)
    section = next(name for name, topics in SECTIONS if t in topics)
    return render_template('help/topic.html', t=t, section=section, sections=SECTIONS,
                           prev=TOPICS[i - 1] if i else None,
                           next=TOPICS[i + 1] if i + 1 < len(TOPICS) else None,
                           topics=BY_SLUG)
