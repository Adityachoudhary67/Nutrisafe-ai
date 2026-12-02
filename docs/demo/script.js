/* Demo — static front-end only. No backend, no live AI, no real location or dispatch.
   Mirrors the interactive dashboard preview without fabricating results. */
(function () {
  'use strict';

  // Cards with sample data
  var cards = [
    { id:'food', title:'Food Intelligence', icon:'🍽️' },
    { id:'lab', title:'Lab Reports', icon:'🧪' },
    { id:'med', title:'Medical Network', icon:'🗺️' },
    { id:'sos', title:'Emergency SOS', icon:'🚨' }
  ];

  function renderCards() {
    var out = '';
    for (var i=0; i<cards.length; i++) {
      out += '<div class="card"><div class="icon">' + cards[i].icon + '</div><h3>' + cards[i].title + '</h3><p class="muted">Sample card.</p></div>';
    }
    return out;
  }

  // Nav links
  var navLinks = document.querySelectorAll('nav mainnav a');
  navLinks.forEach(function (a) {
    a.addEventListener('click', function () {
      document.querySelector('.hero').style.display = 'none';
      document.querySelector('#demo').style.display = 'block';
      document.getElementById('sections').style.display = 'block';
      document.getElementById('how').style.display = 'block';
      document.body.innerHTML = '<div style="padding:40px 20px;font-size:16px;color:var(--text);line-height:1.6;">Loading…</div>';
    });
  });

  // Section headers
  document.querySelectorAll('section h2').forEach(function (h) {
    h.style.marginTop = '24px';
  });

  // Buttons
  document.querySelectorAll('.btn-primary').forEach(function (b) {
    b.addEventListener('click', function () {
      if (document.querySelector('.hero')) {
        document.querySelector('.hero').style.display = 'none';
      }
    });
  });

  // Close hero on nav click
  document.querySelector('.hero').addEventListener('click', function () {
    document.querySelector('.hero').style.display = 'none';
  });
})();
