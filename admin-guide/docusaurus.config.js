module.exports = {
  title: 'CX-OP Administrator Guide',
  url: 'https://localhost',
  baseUrl: '/',
  trailingSlash: true,
  onBrokenLinks: 'throw',
  markdown: {format: 'md', hooks: {onBrokenMarkdownLinks: 'throw'}},
  presets: [['classic', {
    docs: {routeBasePath: '/', sidebarPath: require.resolve('./sidebars.js')},
    theme: {customCss: require.resolve('./guide.css')},
    blog: false,
    pages: false,
    sitemap: false,
  }]],
  themeConfig: {
    navbar: {title: 'CX-OP Administrator Guide', items: [
      {to: '/cli/', label: 'CLI commands', position: 'right'},
      {to: '/references/', label: 'References', position: 'right'},
    ]},
  },
};
