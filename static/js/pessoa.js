// Telas de pessoa: pede confirmação antes de enviar formulários marcados com data-confirm
// (ex.: excluir). Fica neste arquivo, e não em onsubmit="...", porque a CSP do servidor
// (script-src 'self') bloqueia JavaScript escrito dentro do HTML.
document.addEventListener('submit', function (evento) {
    const mensagem = evento.target.dataset ? evento.target.dataset.confirm : undefined;
    if (mensagem && !window.confirm(mensagem)) {
        evento.preventDefault();
    }
});
