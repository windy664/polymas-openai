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
  <path d="M0 500 Q110 452 220 496 Q300 470 380 500 Z" fill="#9ad18b" opacity="0.5"/>
  <path d="M420 500 Q520 456 620 494 Q710 468 800 500 Z" fill="#9ad18b" opacity="0.5"/>

  <!-- ================= GROUND ================= -->
  <rect x="0" y="500" width="800" height="100" fill="url(#grass)"/>
  <path d="M0 502 Q120 482 260 500 T520 498 T800 500 L800 512 L0 512 Z" fill="#79c266" opacity="0.6"/>
  <g stroke="#67b555" stroke-width="3" stroke-linecap="round" opacity="0.65">
    <path d="M72 548 Q78 528 86 548"/>
    <path d="M118 572 Q124 552 132 572"/>
    <path d="M664 552 Q670 532 678 552"/>
    <path d="M712 578 Q718 558 726 578"/>
    <path d="M186 574 Q192 556 200 574"/>
  </g>
  <g fill="#ffd166" opacity="0.9">
    <circle cx="150" cy="536" r="4"/>
    <circle cx="150" cy="536" r="2" fill="#f0962f"/>
    <circle cx="702" cy="528" r="4"/>
    <circle cx="702" cy="528" r="2" fill="#f0962f"/>
  </g>

  <!-- bike shadow -->
  <ellipse cx="396" cy="504" rx="238" ry="16" fill="#1b4332" opacity="0.13"/>

  <!-- ================= FAR LEG (behind the bike) ================= -->
  <path d="M378 268 Q344 350 358 424" fill="none" stroke="#d98b11" stroke-width="13" stroke-linecap="round"/>
  <path d="M358 424 L336 432 L342 412 L370 410 Z" fill="#d98b11" stroke="#b8720a" stroke-width="2.5" stroke-linejoin="round"/>

  <!-- ================= REAR WHEEL ================= -->
  <g>
    <circle cx="230" cy="415" r="85" fill="none" stroke="#2b3138" stroke-width="13"/>
    <circle cx="230" cy="415" r="71" fill="none" stroke="#b9c5d0" stroke-width="4"/>
    <g transform="translate(230,415)" stroke="#cfd8dc" stroke-width="2.5">
      <line x1="0" y1="-71" x2="0" y2="71"/>
      <line x1="-71" y1="0" x2="71" y2="0"/>
      <line x1="-50.2" y1="-50.2" x2="50.2" y2="50.2"/>
      <line x1="50.2" y1="-50.2" x2="-50.2" y2="50.2"/>
      <line x1="-18.4" y1="-68.6" x2="18.4" y2="68.6"/>
      <line x1="18.4" y1="-68.6" x2="-18.4" y2="68.6"/>
      <line x1="-68.6" y1="-18.4" x2="68.6" y2="18.4"/>
      <line x1="68.6" y1="-18.4" x2="-68.6" y2="18.4"/>
    </g>
    <circle cx="230" cy="415" r="12" fill="#546e7a"/>
    <circle cx="230" cy="415" r="4" fill="#eceff1"/>
  </g>

  <!-- ================= FRONT WHEEL ================= -->
  <g>
    <circle cx="560" cy="415" r="85" fill="none" stroke="#2b3138" stroke-width="13"/>
    <circle cx="560" cy="415" r="71" fill="none" stroke="#b9c5d0" stroke-width="4"/>
    <g transform="translate(560,415)" stroke="#cfd8dc" stroke-width="2.5">
      <line x1="0" y1="-71" x2="0" y2="71"/>
      <line x1="-71" y1="0" x2="71" y2="0"/>
      <line x1="-50.2" y1="-50.2" x2="50.2" y2="50.2"/>
      <line x1="50.2" y1="-50.2" x2="-50.2" y2="50.2"/>
      <line x1="-18.4" y1="-68.6" x2="18.4" y2="68.6"/>
      <line x1="18.4" y1="-68.6" x2="-18.4" y2="68.6"/>
      <line x1="-68.6" y1="-18.4" x2="68.6" y2="18.4"/>
      <line x1="68.6" y1="-18.4" x2="-68.6" y2="18.4"/>
    </g>
    <circle cx="560" cy="415" r="12" fill="#546e7a"/>
    <circle cx="560" cy="415" r="4" fill="#eceff1"/>
  </g>

  <!-- ================= CHAIN ================= -->
  <g fill="none" stroke="#7a8c4a" stroke-width="4">
    <path d="M390 389 L230 401"/>
    <path d="M390 441 L230 429"/>
  </g>

  <!-- ================= FRAME ================= -->
  <g fill="none" stroke="#1f9e8f" stroke-width="13" stroke-linecap="round" stroke-linejoin="round">
    <line x1="390" y1="415" x2="325" y2="285"/>
    <line x1="390" y1="415" x2="542" y2="360"/>
    <line x1="325" y1="285" x2="525" y2="290"/>
    <line x1="542" y1="360" x2="525" y2="290"/>
    <line x1="390" y1="415" x2="230" y2="415"/>
    <line x1="325" y1="285" x2="230" y2="415"/>
  </g>
  <g fill="none" stroke="#157a6e" stroke-width="8" stroke-linecap="round">
    <line x1="542" y1="360" x2="560" y2="415"/>
  </g>

  <!-- ================= SADDLE ================= -->
  <line x1="325" y1="285" x2="318" y2="266" stroke="#455a64" stroke-width="10" stroke-linecap="round"/>
  <path d="M280 266 Q316 246 356 262 Q324 280 280 266 Z" fill="#2b3138" stroke="#161b1f" stroke-width="3.5" stroke-linejoin="round"/>

  <!-- ================= HANDLEBAR ================= -->
  <line x1="525" y1="290" x2="532" y2="262" stroke="#455a64" stroke-width="10" stroke-linecap="round"/>
  <path d="M505 268 Q542 244 578 258" fill="none" stroke="#37474f" stroke-width="11" stroke-linecap="round"/>
  <circle cx="578" cy="258" r="7" fill="#2b3138"/>
  <circle cx="512" cy="250" r="9" fill="#ffd166" stroke="#d9a62e" stroke-width="3"/>
  <circle cx="512" cy="250" r="3" fill="#d9a62e"/>

  <!-- ================= CRANKSET ================= -->
  <circle cx="390" cy="415" r="28" fill="none" stroke="#607d8b" stroke-width="7"/>
  <circle cx="390" cy="415" r="31" fill="none" stroke="#8fa4b0" stroke-width="2"/>
  <g stroke="#37474f" stroke-width="9" stroke-linecap="round">
    <line x1="390" y1="415" x2="416" y2="397"/>
    <line x1="390" y1="415" x2="364" y2="433"/>
  </g>
  <rect x="400" y="386" width="46" height="13" rx="5" fill="#2b3138" transform="rotate(-30 423 392)"/>
  <rect x="342" y="427" width="46" height="13" rx="5" fill="#2b3138" transform="rotate(-30 365 433)"/>
  <circle cx="390" cy="415" r="9" fill="#111b1f"/>

  <!-- ================= PELICAN ================= -->
  <!-- tail -->
  <path d="M288 230 Q234 244 212 280 Q258 278 300 256 Z" fill="#e6eef5" stroke="#c9d6e0" stroke-width="3" stroke-linejoin="round"/>

  <!-- body -->
  <ellipse cx="350" cy="214" rx="88" ry="60" fill="url(#plume)" stroke="#c9d6e0" stroke-width="4" transform="rotate(-6 350 214)"/>

  <!-- neck -->
  <path d="M412 194 C452 184 474 166 472 142" fill="none" stroke="#fdfefe" stroke-width="34" stroke-linecap="round"/>
  <path d="M412 194 C452 184 474 166 472 142" fill="none" stroke="#c9d6e0" stroke-width="4" stroke-linecap="round" opacity="0.35"/>

  <!-- head -->
  <circle cx="472" cy="132" r="34" fill="#ffffff" stroke="#c9d6e0" stroke-width="4"/>

  <!-- upper beak -->
  <path d="M496 118 Q588 122 646 150 Q588 142 498 140 Z" fill="url(#beak)" stroke="#cf7c24" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M640 148 Q654 152 650 160" fill="none" stroke="#cf7c24" stroke-width="3" stroke-linecap="round"/>

  <!-- pouch -->
  <path d="M498 140 Q548 152 594 146 Q582 210 530 196 Q504 182 498 140 Z" fill="url(#pouch)" stroke="#cf7c24" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M508 146 Q550 160 586 150" fill="none" stroke="#d98b11" stroke-width="2.5" stroke-linecap="round" opacity="0.7"/>

  <!-- eye -->
  <circle cx="491" cy="125" r="6.5" fill="#1b2226"/>
  <circle cx="493" cy="123" r="2.2" fill="#ffffff"/>

  <!-- cheek -->
  <circle cx="454" cy="154" r="9" fill="#ffb3c6" opacity="0.5"/>

  <!-- helmet -->
  <path d="M438 130 Q472 72 506 130 Q472 118 438 130 Z" fill="#e4572e" stroke="#b94d36" stroke-width="3.5" stroke-linejoin="round"/>
  <path d="M502 126 Q518 120 526 132" fill="none" stroke="#b94d36" stroke-width="4" stroke-linecap="round"/>
  <path d="M456 118 Q472 92 490 116" fill="none" stroke="#ffd6c9" stroke-width="4" stroke-linecap="round" opacity="0.85"/>

  <!-- ================= WING (gripping the handlebar) ================= -->
  <path d="M398 192 C452 172 512 210 566 258 L578 272 C528 284 462 278 412 264 C386 254 380 208 398 192 Z"
        fill="#e9f0f6" stroke="#bac7d3" stroke-width="4" stroke-linejoin="round"/>
  <g fill="none" stroke="#bac7d3" stroke-width="3" stroke-linecap="round">
    <path d="M420 212 Q470 208 514 228"/>
    <path d="M412 228 Q460 226 510 240"/>
    <path d="M432 248 Q472 246 512 252"/>
  </g>

  <!-- ================= NEAR LEG (in front of the bike) ================= -->
  <path d="M392 262 Q430 336 422 390" fill="none" stroke="#f5a623" stroke-width="14" stroke-linecap="round"/>
  <path d="M392 262 Q430 336 422 390" fill="none" stroke="#ffc45e" stroke-width="5" stroke-linecap="round" opacity="0.55"/>
  <path d="M422 390 L400 400 L406 380 L432 378 Z" fill="#f5a623" stroke="#cf7c24" stroke-width="2.5" stroke-linejoin="round"/>

  <!-- ================= MOTION LINES ================= -->
  <g stroke="#ffffff" stroke-width="5" stroke-linecap="round" opacity="0.6">
    <line x1="90" y1="300" x2="166" y2="300"/>
    <line x1="64" y1="338" x2="146" y2="338"/>
    <line x1="104" y1="376" x2="178" y2="376"/>
  </g>
</svg>
```<br/><span style="color: #C9CDD4;">（AI生成）</span>