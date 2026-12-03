```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600" width="800" height="600" role="img" aria-label="A pelican riding a bicycle">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#b8e4fb"/>
      <stop offset="62%" stop-color="#e6f6ff"/>
      <stop offset="100%" stop-color="#f8fdff"/>
    </linearGradient>
    <linearGradient id="grass" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#bde3ab"/>
      <stop offset="100%" stop-color="#84c46f"/>
    </linearGradient>
    <linearGradient id="plume" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="100%" stop-color="#e6eef5"/>
    </linearGradient>
    <linearGradient id="beak" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ffd166"/>
      <stop offset="100%" stop-color="#f0962f"/>
    </linearGradient>
    <linearGradient id="pouch" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#ffc75f"/>
      <stop offset="100%" stop-color="#ef8b1e"/>
    </linearGradient>
    <radialGradient id="sun" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#fff6bd"/>
      <stop offset="70%" stop-color="#fff0a0" stop-opacity="0.85"/>
      <stop offset="100%" stop-color="#fff3a6" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <!-- ================= SKY ================= -->
  <rect x="0" y="0" width="800" height="600" fill="url(#sky)"/>
  <circle cx="688" cy="94" r="94" fill="url(#sun)"/>
  <circle cx="688" cy="94" r="40" fill="#fff4b0"/>

  <!-- clouds -->
  <g fill="#ffffff" opacity="0.85">
    <ellipse cx="118" cy="112" rx="58" ry="21"/>
    <ellipse cx="152" cy="100" rx="40" ry="17"/>
    <ellipse cx="84" cy="101" rx="30" ry="14"/>
    <ellipse cx="430" cy="84" rx="46" ry="17"/>
    <ellipse cx="462" cy="74" rx="30" ry="13"/>
    <ellipse cx="650" cy="186" rx="40" ry="14"/>
    <ellipse cx="680" cy="176" rx="27" ry="11"/>
  </g>

  <!-- distant hills -->
  <path d="M0 500 Q110 452 220 496 Q300 470 380 500 Z" fill="#9ad18b" opacity="0.55"/>
  <path d="M420 500 Q520 456 620 494 Q710 468 800 500 Z" fill="#9ad18b" opacity="0.55"/>

  <!-- ================= GROUND ================= -->
  <rect x="0" y="542" width="800" height="58" fill="url(#grass)"/>
  <path d="M0 542 Q120 522 260 540 T520 538 T800 540 L800 552 L0 552 Z" fill="#79c266" opacity="0.6"/>
  <g stroke="#67b555" stroke-width="3" stroke-linecap="round" opacity="0.65">
    <path d="M72 566 Q78 548 86 566"/>
    <path d="M114 584 Q120 566 128 584"/>
    <path d="M664 570 Q670 552 678 570"/>
    <path d="M712 590 Q718 572 726 590"/>
    <path d="M186 586 Q192 570 200 586"/>
  </g>
  <g fill="#ffd166" opacity="0.9">
    <circle cx="150" cy="556" r="4"/>
    <circle cx="150" cy="556" r="2" fill="#f0962f"/>
    <circle cx="700" cy="548" r="4"/>
    <circle cx="700" cy="548" r="2" fill="#f0962f"/>
  </g>

  <!-- bike shadow -->
  <ellipse cx="400" cy="545" rx="235" ry="16" fill="#1b4332" opacity="0.13"/>

  <!-- ================= FAR LEG (behind the bike) ================= -->
  <path d="M386 284 Q352 376 366 466" fill="none" stroke="#d98b11" stroke-width="13" stroke-linecap="round"/>
  <path d="M366 466 L344 474 L350 456 L376 454 Z" fill="#d98b11" stroke="#b8720a" stroke-width="2.5" stroke-linejoin="round"/>

  <!-- ================= REAR WHEEL ================= -->
  <g>
    <circle cx="245" cy="450" r="86" fill="none" stroke="#2b3138" stroke-width="13"/>
    <circle cx="245" cy="450" r="71" fill="none" stroke="#b9c5d0" stroke-width="4"/>
    <g transform="translate(245,450)" stroke="#cfd8dc" stroke-width="2.5">
      <line x1="0" y1="-71" x2="0" y2="71"/>
      <line x1="-71" y1="0" x2="71" y2="0"/>
      <line x1="-50.2" y1="-50.2" x2="50.2" y2="50.2"/>
      <line x1="50.2" y1="-50.2" x2="-50.2" y2="50.2"/>
      <line x1="-18.4" y1="-68.6" x2="18.4" y2="68.6"/>
      <line x1="18.4" y1="-68.6" x2="-18.4" y2="68.6"/>
      <line x1="-68.6" y1="-18.4" x2="68.6" y2="18.4"/>
      <line x1="68.6" y1="-18.4" x2="-68.6" y2="18.4"/>
    </g>
    <circle cx="245" cy="450" r="12" fill="#546e7a"/>
    <circle cx="245" cy="450" r="4" fill="#eceff1"/>
  </g>

  <!-- ================= FRONT WHEEL ================= -->
  <g>
    <circle cx="552" cy="450" r="86" fill="none" stroke="#2b3138" stroke-width="13"/>
    <circle cx="552" cy="450" r="71" fill="none" stroke="#b9c5d0" stroke-width="4"/>
    <g transform="translate(552,450)" stroke="#cfd8dc" stroke-width="2.5">
      <line x1="0" y1="-71" x2="0" y2="71"/>
      <line x1="-71" y1="0" x2="71" y2="0"/>
      <line x1="-50.2" y1="-50.2" x2="50.2" y2="50.2"/>
      <line x1="50.2" y1="-50.2" x2="-50.2" y2="50.2"/>
      <line x1="-18.4" y1="-68.6" x2="18.4" y2="68.6"/>
      <line x1="18.4" y1="-68.6" x2="-18.4" y2="68.6"/>
      <line x1="-68.6" y1="-18.4" x2="68.6" y2="18.4"/>
      <line x1="68.6" y1="-18.4" x2="-68.6" y2="18.4"/>
    </g>
    <circle cx="552" cy="450" r="12" fill="#546e7a"/>
    <circle cx="552" cy="450" r="4" fill="#eceff1"/>
  </g>

  <!-- ================= CHAIN ================= -->
  <g fill="none" stroke="#7a8c4a" stroke-width="4">
    <path d="M400 420 L245 435"/>
    <path d="M400 476 L245 465"/>
  </g>

  <!-- ================= FRAME ================= -->
  <g fill="none" stroke="#1f9e8f" stroke-width="13" stroke-linecap="round" stroke-linejoin="round">
    <line x1="245" y1="450" x2="400" y2="448"/>
    <line x1="245" y1="450" x2="342" y2="305"/>
    <line x1="400" y1="448" x2="342" y2="305"/>
    <line x1="342" y1="305" x2="518" y2="318"/>
    <line x1="400" y1="448" x2="534" y2="388"/>
    <line x1="534" y1="388" x2="518" y2="318"/>
    <line x1="534" y1="388" x2="552" y2="450"/>
  </g>
  <line x1="534" y1="388" x2="552" y2="450" fill="none" stroke="#157a6e" stroke-width="7" stroke-linecap="round"/>

  <!-- ================= SADDLE ================= -->
  <line x1="342" y1="305" x2="334" y2="288" stroke="#455a64" stroke-width="10" stroke-linecap="round"/>
  <path d="M296 288 Q332 268 372 284 Q340 302 296 288 Z" fill="#2b3138" stroke="#161b1f" stroke-width="3.5" stroke-linejoin="round"/>

  <!-- ================= HANDLEBAR ================= -->
  <line x1="518" y1="318" x2="528" y2="288" stroke="#455a64" stroke-width="10" stroke-linecap="round"/>
  <path d="M500 292 Q536 268 572 282" fill="none" stroke="#37474f" stroke-width="11" stroke-linecap="round"/>
  <circle cx="572" cy="282" r="7" fill="#2b3138"/>
  <circle cx="508" cy="274" r="9" fill="#ffd166" stroke="#d9a62e" stroke-width="3"/>
  <circle cx="508" cy="274" r="3" fill="#d9a62e"/>

  <!-- ================= CRANKSET ================= -->
  <circle cx="400" cy="448" r="28" fill="none" stroke="#607d8b" stroke-width="7"/>
  <circle cx="400" cy="448" r="31" fill="none" stroke="#8fa4b0" stroke-width="2"/>
  <g stroke="#37474f" stroke-width="9" stroke-linecap="round">
    <line x1="400" y1="448" x2="426" y2="424"/>
    <line x1="400" y1="448" x2="374" y2="472"/>
  </g>
  <rect x="405" y="418" width="42" height="12" rx="5" fill="#2b3138"/>
  <rect x="353" y="466" width="42" height="12" rx="5" fill="#2b3138"/>
  <circle cx="400" cy="448" r="9" fill="#111b1f"/>

  <!-- ================= PELICAN ================= -->
  <!-- tail -->
  <path d="M300 254 Q248 264 228 294 Q270 290 310 274 Z" fill="#e6eef5" stroke="#c9d6e0" stroke-width="3" stroke-linejoin="round"/>

  <!-- body -->
  <ellipse cx="368" cy="228" rx="88" ry="60" fill="url(#plume)" stroke="#c9d6e0" stroke-width="4" transform="rotate(-6 368 228)"/>

  <!-- neck -->
  <path d="M426 212 C470 202 496 184 492 158" fill="none" stroke="#fdfefe" stroke-width="34" stroke-linecap="round"/>
  <path d="M426 212 C470 202 496 184 492 158" fill="none" stroke="#c9d6e0" stroke-width="4" stroke-linecap="round" opacity="0.35"/>

  <!-- head -->
  <circle cx="488" cy="138" r="36" fill="#ffffff" stroke="#c9d6e0" stroke-width="4"/>

  <!-- upper beak -->
  <path d="M514 124 Q604 128 660 156 Q602 148 514 146 Z" fill="url(#beak)" stroke="#cf7c24" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M654 154 Q668 158 664 166" fill="none" stroke="#cf7c24" stroke-width="3" stroke-linecap="round"/>

  <!-- pouch -->
  <path d="M514 146 Q562 158 608 152 Q594 216 542 202 Q516 188 514 146 Z" fill="url(#pouch)" stroke="#cf7c24" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M524 152 Q566 166 600 156" fill="none" stroke="#d98b11" stroke-width="2.5" stroke-linecap="round" opacity="0.7"/>

  <!-- eye -->
  <circle cx="507" cy="131" r="6.5" fill="#1b2226"/>
  <circle cx="509" cy="129" r="2.2" fill="#ffffff"/>

  <!-- cheek -->
  <circle cx="470" cy="160" r="9" fill="#ffb3c6" opacity="0.5"/>

  <!-- helmet -->
  <path d="M452 130 Q488 76 524 128 Q488 138 452 130 Z" fill="#e4572e" stroke="#b94d36" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M518 126 Q534 124 540 134" fill="none" stroke="#b94d36" stroke-width="4" stroke-linecap="round"/>
  <path d="M470 122 Q488 96 506 120" fill="none" stroke="#ffd6c9" stroke-width="4" stroke-linecap="round" opacity="0.8"/>

  <!-- ================= WING (gripping the handlebar) ================= -->
  <path d="M390 210 C450 188 512 214 566 252 L578 272 C528 280 466 276 414 268 C388 262 376 230 390 210 Z"
        fill="#e9f0f6" stroke="#bac7d3" stroke-width="4" stroke-linejoin="round"/>
  <g fill="none" stroke="#bac7d3" stroke-width="3" stroke-linecap="round">
    <path d="M416 230 Q464 226 508 246"/>
    <path d="M410 246 Q458 244 506 258"/>
    <path d="M432 262 Q472 260 514 266"/>
  </g>

  <!-- ================= NEAR LEG (in front of the bike) ================= -->
  <path d="M398 282 Q432 356 428 418" fill="none" stroke="#f5a623" stroke-width="14" stroke-linecap="round"/>
  <path d="M398 282 Q432 356 428 418" fill="none" stroke="#ffc45e" stroke-width="5" stroke-linecap="round" opacity="0.55"/>
  <path d="M428 418 L408 428 L414 408 L440 406 Z" fill="#f5a623" stroke="#cf7c24" stroke-width="2.5" stroke-linejoin="round"/>

  <!-- ================= MOTION LINES ================= -->
  <g stroke="#ffffff" stroke-width="5" stroke-linecap="round" opacity="0.6">
    <line x1="92" y1="336" x2="168" y2="336"/>
    <line x1="68" y1="372" x2="150" y2="372"/>
    <line x1="106" y1="408" x2="180" y2="408"/>
  </g>
</svg>
```<br/><span style="color: #C9CDD4;">（AI生成）</span>