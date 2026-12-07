// Painel de monitoramento. Os cliques são ligados aqui, e não com onclick="..." no HTML,
// porque a CSP do servidor (script-src 'self') bloqueia JavaScript escrito dentro do HTML.
let alertIntervalId = null;

function playAlertSound() {
    try {
        const audioContext = new AudioContext();
        const oscillator = audioContext.createOscillator();
        const gainNode = audioContext.createGain();

        oscillator.connect(gainNode);
        gainNode.connect(audioContext.destination);

        oscillator.frequency.setValueAtTime(800, audioContext.currentTime);
        gainNode.gain.setValueAtTime(0.2, audioContext.currentTime);

        oscillator.start();
        oscillator.stop(audioContext.currentTime + 0.2);
    } catch (error) {
        console.warn('Não foi possível reproduzir som:', error);
    }
}

const socket = io();
const statusDot = document.getElementById('statusDot');
const statusText = document.getElementById('statusText');
const modal = document.getElementById('myModal');
const modalBody = document.getElementById('modal-body');

function irParaLogin() {
    window.location.href = '/login?next=' + encodeURIComponent(window.location.pathname);
}

function marcarConexao(conectado, texto) {
    statusDot.className = 'status-dot ' + (conectado ? 'connected' : 'disconnected');
    statusText.textContent = texto;
}

// Todos os cartões da casa: dois moradores na mesma casa geram dois cartões, e o alerta acende os dois
function cartoesDaCasa(numeroCasa) {
    return document.querySelectorAll('.house[data-casa="' + CSS.escape(String(numeroCasa)) + '"]');
}

socket.on('connect', function() {
    marcarConexao(true, 'Conectado ao servidor');
});

socket.on('disconnect', function(motivo) {
    marcarConexao(false, 'Desconectado do servidor');
    // O servidor só derruba o painel quando a sessão acaba (Sair em outra aba, senha trocada,
    // operador removido; controllers/paineis.py). O cliente não reconectaria sozinho: vai ao
    // login, que devolve o painel se a sessão ainda valer. Queda de rede ou reinício do
    // servidor chegam com outro motivo e reconectam sozinhos.
    if (motivo === 'io server disconnect') {
        irParaLogin();
    }
});

socket.on('connect_error', function(erro) {
    if (erro && erro.message === 'nao_autenticado') {
        irParaLogin();
        return;
    }
    marcarConexao(false, 'Desconectado do servidor');
});

socket.on('novo_alerta', function(data) {
    const cartoes = cartoesDaCasa(data.casa);
    if (cartoes.length > 0) {
        //playAlertSound();
        //alertIntervalId = setInterval(playAlertSound, 2000);
    }
    cartoes.forEach(function(cartao) {
        cartao.classList.remove('normal');
        cartao.classList.add('alert');
        cartao.querySelector('.house-status').textContent = data.alerta;
    });
});

function encerrarAlerta(numeroCasa) {
    clearInterval(alertIntervalId);
    alertIntervalId = null;
    cartoesDaCasa(numeroCasa).forEach(function(cartao) {
        cartao.classList.remove('alert');
        cartao.classList.add('normal');
        cartao.querySelector('.house-status').textContent = 'Casa ' + numeroCasa;
    });
}

function mostrarDetalhes(idPessoa) {
    modalBody.textContent = 'Carregando detalhes...';
    modal.style.display = 'block';

    // X-Requested-With: com a sessão encerrada o servidor responde 401 em vez de mandar a
    // página de login, que acabaria desenhada dentro do modal
    fetch('/pessoa/modal/' + encodeURIComponent(idPessoa), {
        headers: { 'X-Requested-With': 'fetch' },
        credentials: 'same-origin'
    })
        .then(function(response) {
            if (response.status === 401) {
                irParaLogin();
                throw new Error('sessão encerrada');
            }
            if (!response.ok) {
                throw new Error('Erro na requisição: ' + response.status);
            }
            return response.text();
        })
        .then(function(html) {
            // HTML montado pelo servidor; o Jinja já escapou os dados do morador
            modalBody.innerHTML = html;
        })
        .catch(function(error) {
            console.error('Erro:', error);
            modalBody.textContent = 'Não foi possível carregar os detalhes.';
        });
}

function fecharModal() {
    modal.style.display = 'none';
}

document.querySelectorAll('.house').forEach(function(cartao) {
    cartao.addEventListener('click', function() {
        if (cartao.classList.contains('alert')) {
            encerrarAlerta(cartao.dataset.casa);
        } else {
            mostrarDetalhes(cartao.dataset.id);
        }
    });
});

document.getElementById('fecharModal').addEventListener('click', fecharModal);

window.addEventListener('click', function(event) {
    if (event.target === modal) {
        fecharModal();
    }
});
