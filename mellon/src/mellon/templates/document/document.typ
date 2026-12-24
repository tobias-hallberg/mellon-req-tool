// The exported PDF's layout. mellon.export fills it in: everything the PDF
// shows arrives as JSON in sys.inputs.document and is placed as plain strings,
// so text from a document is never read as Typst markup or code.
//
// Requirements: MELLON-PDF-SRS-80, MELLON-PDF-SRS-81, MELLON-PDF-SRS-82, MELLON-PDF-SRS-98,
//   MELLON-PDF-SRS-85, MELLON-PDF-SRS-99, MELLON-PDF-SRS-100, MELLON-PDF-SRS-101,
//   MELLON-PDF-SRS-102, MELLON-PDF-SRS-103, MELLON-PDF-SRS-104, MELLON-PDF-SRS-169,
//   MELLON-PDF-SRS-105, MELLON-PDF-SRS-106, MELLON-PDF-SRS-113, MELLON-PDF-SRS-117,
//   MELLON-PDF-SRS-119, MELLON-PDF-SRS-122, MELLON-PDF-SRS-133, MELLON-PDF-SRS-137

#let doc = json(bytes(sys.inputs.document))

#let ink = rgb("#1a1d21")
#let muted = rgb("#5b626b")
#let faint = rgb("#8b929b")
#let accent = rgb("#17686d")
#let hairline = rgb("#d5d9dd")
#let shade = rgb("#f1f4f5")
#let warning = rgb("#8a4b00")
#let warning-shade = rgb("#fdf5e8")

#set document(
  title: if doc.title != "" { doc.title } else { doc.id },
  author: if doc.author != "" { (doc.author,) } else { () },
  keywords: ("Mellon " + doc.mellon,),
  date: datetime.today(),
)

// Ligatures are off so that a search for the text as typed finds it, and
// nothing is hyphenated: a hyphen added at a line end could be read as part of
// a name or a value.
#set text(
  font: "IBM Plex Sans", size: 9.5pt, fill: ink, lang: "en",
  hyphenate: false, ligatures: false, costs: (runt: 400%),
)
// Typst lists the semibold face as a family of its own.
#let heavy = (font: ("IBM Plex Sans SmBld", "IBM Plex Sans"), weight: "semibold")
#show strong: it => text(..heavy, it.body)
#set par(leading: 0.62em, spacing: 0.9em, justify: false, linebreaks: "optimized")

// ---- Text -----------------------------------------------------------------

// A run of text is a list of strings, {ref: id} parts, and none where a word too
// long for its line may break. An object's ID never
// breaks over two lines, and leads to the object when this PDF shows it.
#let object-id(part, body: auto) = {
  let shown = box(if body == auto { part.ref } else { body })
  if part.here { link(label("object-" + part.ref), shown) } else { shown }
}
#let run(parts) = for part in parts {
  if part == none { box() } else if type(part) == str { part } else { object-id(part) }
}

#let caption(kind, number, parts) = {
  set text(size: 8.5pt)
  strong(kind + " " + str(number) + if parts.len() > 0 { ":" })
  if parts.len() > 0 { " " + run(parts) }
}

// ---- Cover ----------------------------------------------------------------

#set page(paper: "a4", margin: (left: 25mm, right: 20mm, top: 30mm, bottom: 24mm))

#let field(name, value) = {
  text(size: 8pt, fill: muted, name)
  linebreak()
  text(size: 10.5pt, run(value))
}

#{
  set par(spacing: 0pt)
  v(62mm)
  text(size: 12pt, ..heavy, fill: accent, doc.id)
  v(5mm)
  if doc.title != "" {
    let size = if doc.title.len() <= 80 { 28pt } else if doc.title.len() <= 200 { 20pt } else { 14pt }
    block(width: 88%, {
      set par(leading: 0.4em)
      text(size: size, ..heavy, run(doc.cover-title))
    })
    v(9mm)
  }
  line(length: 100%, stroke: 1.2pt + accent)
  v(7mm)
  if doc.fields.len() > 0 {
    set par(leading: 0.75em)
    grid(
      columns: (1fr,) * 4, column-gutter: 6mm, row-gutter: 7mm,
      ..doc.fields.map(f => field(f.at(0), f.at(1))),
    )
  }
  if doc.notes.len() > 0 {
    v(12mm)
    block(
      width: 100%, fill: warning-shade, inset: (x: 4.5mm, y: 4mm),
      stroke: (left: 2pt + warning),
      {
        set par(leading: 0.55em, spacing: 2.6mm)
        text(..heavy, fill: warning)[Before you rely on this PDF]
        for note in doc.notes { parbreak(); run(note) }
      },
    )
  }
}

// ---- Running header and footer --------------------------------------------

#set page(
  margin: (left: 25mm, right: 20mm, top: 30mm, bottom: 22mm),
  header-ascent: 7mm,
  footer-descent: 8mm,
  header: {
    set text(size: 8pt, fill: muted)
    set par(leading: 0.5em)
    grid(
      columns: (1fr, if doc.issued.wide { 40% } else { auto }), column-gutter: 8mm,
      align: (left + bottom, right + bottom),
      { text(..heavy, fill: ink, doc.id)
        if doc.title != "" { h(3mm); run(doc.header-title) } },
      run(doc.issued.text),
    )
    if doc.page-notes != ("",) {
      v(-1.6mm)
      align(right, text(fill: warning, run(doc.page-notes)))
    }
    v(-1.2mm)
    line(length: 100%, stroke: 0.5pt + hairline)
  },
  footer: {
    set text(size: 8pt, fill: muted)
    h(1fr)
    context [Page #counter(page).display() of #counter(page).final().first()]
  },
)

// ---- Contents -------------------------------------------------------------

#show outline.entry: it => {
  let top = it.level == 1
  let gap = if top { 4mm } else { 2.6mm }
  let number = it.element.numbering
  let indent = (0mm, 8mm, 18mm).at(it.level - 1)
  let width = (8mm, 10mm, 13mm).at(it.level - 1)
  block(above: gap, below: 0pt, link(it.element.location(), {
    set text(fill: if it.level < 3 { ink } else { muted })
    set text(..heavy) if top
    grid(
      columns: (indent, width, 1fr, 10mm), align: (left, left, left, right + bottom),
      [], it.prefix(),
      { it.body(); [ ]
        box(width: 1fr, text(fill: faint, font: "IBM Plex Sans", weight: "regular", repeat(gap: 1.2mm)[.])) },
      it.page(),
    )
  }))
}

#pagebreak()
#block(below: 8mm, text(size: 18pt, ..heavy)[Contents])
#outline(title: none, depth: 3)
#pagebreak()

// ---- Headings -------------------------------------------------------------

#set heading(numbering: "1.1")
#show heading: it => {
  let n = calc.min(it.level, 4) - 1
  let size = (16pt, 12.5pt, 10.5pt, 9.5pt).at(n)
  let above = (11mm, 8mm, 6.5mm, 6mm).at(n)
  let below = (4.5mm, 3.6mm, 3.2mm, 3mm).at(n)
  block(above: above, below: below, sticky: true, width: 100%, {
    set text(size: size, ..heavy)
    set par(leading: 0.45em)
    grid(
      columns: (auto, 1fr), column-gutter: 0.75em,
      text(fill: accent, counter(heading).display(it.numbering)), it.body,
    )
  })
}

// ---- Tables ---------------------------------------------------------------

#let cell(c) = {
  let body = if c.header { strong(run(c.text)) } else { run(c.text) }
  table.cell(
    colspan: c.colspan, rowspan: c.rowspan,
    fill: if c.header { shade },
    align: if c.rowspan > 1 { horizon } else { auto },
    body,
  )
}

#let data-table(t) = {
  set text(size: 8.5pt)
  set par(leading: 0.5em)
  let aligns = t.columns.map(a => (left: left, center: center, right: right).at(a))
  table(
    columns: t.columns.len(),
    align: aligns,
    inset: (x: 2.2mm, y: 1.5mm),
    stroke: (_, y) => (
      top: if y == 0 { 0.8pt + muted } else { 0.4pt + hairline },
      bottom: 0.4pt + hairline,
    ),
    ..if t.head.len() > 0 { (table.header(..t.head.map(cell)),) },
    ..t.body.map(cell),
    table.hline(stroke: 0.8pt + muted),
  )
}

// ---- Figures --------------------------------------------------------------

// Scaled down, never up, to fit the width and leave room for what goes with it.
#let figure-image(file) = layout(space => context {
  let drawing = image(file)
  let natural = measure(drawing)
  let factor = calc.min(1, space.width / natural.width, 130mm / natural.height)
  align(center, image(file, width: natural.width * factor))
})

#let figure-count = counter("figure")
#let show-figure(it, text) = {
  block(above: 3mm, below: 2.2mm, width: 100%, sticky: true, figure-image(it.figure))
  figure-count.step()
  align(center, context caption("Figure", figure-count.get().first(), text))
}

#let placeholder(note) = block(
  above: 2.5mm, below: 2mm, width: 100%, inset: (x: 3mm, y: 2.5mm),
  stroke: (paint: hairline, thickness: 0.8pt, dash: "dashed"),
  text(size: 8.5pt, fill: muted, note),
)

// ---- Objects --------------------------------------------------------------

#let short-attributes(pairs) = text(size: 8pt, pairs.map(a => box({
  text(fill: faint, a.at(0)); h(1.2mm); text(fill: muted, a.at(1))
})).join(h(5mm, weak: true) + sym.zws))

#let attributes(it, short: true) = {
  set text(size: 8pt)
  set par(leading: 0.55em)
  if short and it.short.len() > 0 {
    block(above: 3mm, below: 0pt, short-attributes(it.short))
  }
  for a in it.long {
    block(above: 3mm, below: 0pt, {
      text(fill: faint, a.at(0)); h(1.2mm); text(fill: muted, run(a.at(1)))
    })
  }
}

#let object(it) = block(above: 0pt, below: 0pt, inset: (left: it.indent * 6mm), block(
  above: 0pt, below: 0pt, width: 100%, breakable: not it.whole,
  inset: (bottom: 4mm),
  {
    // Under the page header's rule, one more would only double it.
    block(above: 0pt, below: 3mm, height: 0.5pt, width: 100%, sticky: true, context {
      if here().position().y > 35mm { line(length: 100%, stroke: 0.5pt + hairline) }
    })
    block(above: 0pt, below: 2.6mm, sticky: true)[
      #text(size: 8.5pt, ..heavy, fill: accent, it.id)
      #label("object-" + it.id)
    ]
    if it.table != none {
      block(above: 0pt, below: 2.6mm, sticky: true, caption("Table", it.table.number, it.text))
      data-table(it.table)
      if it.figure != none { show-figure(it, ()) }
    } else if it.figure != none {
      show-figure(it, it.text)
    } else {
      block(above: 0pt, below: 0pt, {
        run(it.text)
        // On an object that may break over pages, the attributes are the
        // paragraph's last line, because Typst never leaves that line alone on
        // a page. The empty box makes the room above it.
        if not it.whole and it.note == "" and it.short.len() > 0 {
          linebreak()
          box(height: 3mm + 6pt)
          short-attributes(it.short)
        }
      })
    }
    if it.note != "" { placeholder(it.note) }
    attributes(it, short: it.whole or it.note != "" or it.table != none or it.figure != none)
  },
))

#let section(it) = {
  [#heading(level: it.level, bookmarked: it.level <= 3, run(it.title)) #label("object-" + it.id)]
  if it.figure != none { show-figure(it, ()) }
  if it.note != "" { placeholder(it.note) }
}

#for it in doc.items {
  if it.kind == "heading" { section(it) } else { object(it) }
}
#if doc.items.len() == 0 {
  text(fill: muted)[This document has no objects.]
}

// ---- Traceability ---------------------------------------------------------

#if doc.trace != none {
  let trace = doc.trace
  pagebreak(weak: true)
  heading(level: 1)[Traceability]
  for sentence in trace.summary { block(above: 0pt, below: 2.8mm, sentence) }

  heading(level: 2, "Links to " + trace.parents.map(run).join(", "))
  if trace.rows.len() == 0 {
    text(fill: muted)[This document has no objects to trace.]
  } else {
    set text(size: 8pt)
    set par(leading: 0.5em)
    columns(if trace.wide { 1 } else { 2 }, gutter: 8mm, table(
      columns: (auto, 1fr),
      inset: (x, _) => (left: 0pt, right: if x == 0 { 6mm } else { 0pt }, y: 1.2mm),
      stroke: (_, _) => (bottom: 0.4pt + hairline),
      table.header(..("Object", "Linked objects").map(t => strong(t))),
      ..for row in trace.rows {
        (object-id(row.id),
         if row.targets.len() == 0 { text(fill: faint)[none] }
         else { row.targets.map(t => {
           object-id(t)
           if t.state != "" { text(fill: warning, " (" + t.state + ")") }
         }).join(", ") })
      },
    ))
  }
  for parent in trace.uncovered {
    heading(level: 2, "Uncovered objects in " + run(parent.name))
    if parent.missing {
      run(parent.name) + " could not be loaded, so its objects are not listed."
    } else if parent.ids.len() == 0 {
      "Every object in " + run(parent.name) + " has a link from this document."
    } else {
      set text(size: 8.5pt)
      parent.ids.map(i => box(i)).join(", ")
    }
  }
}
