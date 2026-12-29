// Serve the packaged artwork in the browser tests' offline network fixtures.
const path = require('node:path');

module.exports = async function mockBrand(target) {
  await target.route(/\/brand\/(iris\.css|LEHUE_L4-C_App(\.svg|\.ico|_180\.png))$/, route => {
    const name = path.basename(new URL(route.request().url()).pathname);
    return route.fulfill({path:path.join(__dirname,'../app/web/brand',name)});
  });
};
