module.exports = {
  title: 'Grafana for Aruba Streaming API',
  url: 'https://localhost',
  baseUrl: process.env.GUIDE_BASE_URL || '/',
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
    navbar: {title: 'Grafana for Aruba Streaming API', items: [
      {to: '/cli/', label: 'CLI commands', position: 'right'},
      {to: '/references/', label: 'References', position: 'right'},
    ]},
  },
};
